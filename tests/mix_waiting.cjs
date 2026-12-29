'use strict';
// Open the actual waiting screen from a saved, in-flight download.
const test = require('node:test');
const assert = require('node:assert/strict');
const { chrome, launch, text } = require('./sheet_browser.js');

for (const [width, height, opening] of [[320, 568, null], [390, 844, 65], [667, 320, 65], [1440, 900, 65]]) {
  test('Waiting at ' + width + ': honest progress and reachable actions', { skip: !chrome() }, async () => {
    const id = 'tt8234657';
    const backdrop = width === 320 ? null : '/art/film';
    const film = { id, kind: 'movie', title: 'On the way', year: '2020', genres: [], episodes: [], backdrop };
    const download = {
      hash: 'a'.repeat(40), phase: 'downloading', progress: .078, dlspeed: 1024000, seeds: 4,
      stream: { media: { id: 9, size: 200000000 }, fraction: .078, need_bytes: 24000000, opening, ready: false },
      wait: { stage: 'downloading', connected: true, peers: 4, seeds: 4, age: 15 },
    };
    const b = await launch({ viewport: { width, height }, mobile: width < 768,
      storage: { 'clearstream.rights.sbx-member': '1' },
      answers: {
        ['/api/entertainment/title/movie/' + id]: film,
        ['/api/entertainment/availability/movie/' + id]: { local: [], downloads: [download], partial: false },
        '/art/film': text('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="white"/></svg>', 'image/svg+xml'),
      },
    });
    try {
      await b.open('#/title/movie/' + id);
      const play = '#title-dialog[open] .hero-actions .btn-primary:not(.is-pending)';
      await b.waitFor(sel => !!document.querySelector(sel), {}, play);
      await b.click(play);
      await b.waitFor(() => document.querySelector('.prep-caption')?.textContent === 'Downloading the start…');
      await b.waitFor(() => !document.getAnimations().some(a => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity));
      if (backdrop) await b.waitFor(() => document.querySelector('.prep-art')?.naturalWidth > 0);
      await b.click('.prep-more summary');
      await b.waitFor(() => !!document.querySelector('.prep-more[open]'));
      const view = await b.evaluate(() => {
        const q = selector => document.querySelector(selector);
        const body = q('.prep-body'), meter = q('.prep-meter'), art = q('.prep-art');
        const caption = getComputedStyle(q('.prep-caption'));
        return {
          art: !!art?.naturalWidth,
          clear: body.getBoundingClientRect().top >= q('.player-back').getBoundingClientRect().bottom &&
            body.getBoundingClientRect().bottom <= innerHeight + 1,
          family: caption.fontFamily, weight: caption.fontWeight,
          pct: meter.clientWidth ? meter.value : null,
          words: q('.prep-detail').innerText,
          size: parseFloat(caption.fontSize),
          spinner: q('.prep-body .player-spinner').clientWidth,
          overflow: body.scrollWidth - body.clientWidth,
          // #309: no "Choose a different version" under the spinner while the wait is young (it comes once slow).
          offered: [...document.querySelectorAll('.prep-body button')].filter(n => n.offsetParent).map(n => n.textContent),
          actions: ['.prep-more summary', '.player-back'].map(selector => {
            const node = q(selector);
            node.scrollIntoView({ block: 'nearest' });
            const r = node.getBoundingClientRect();
            return [selector, r.height, node.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))];
          }),
        };
      });
      assert.equal(view.art, !!backdrop);
      assert.ok(view.clear, JSON.stringify(view));
      assert.match(view.family, /^"?Inter"?,/);
      assert.equal(view.weight, '600');
      assert.equal(view.pct, opening);
      assert.equal(view.words.includes('65% of the opening'), opening === 65);
      assert.ok(view.size >= 24 && view.spinner > 0 && view.spinner <= 44 && !view.overflow, JSON.stringify(view));
      assert.deepEqual(view.offered, [], 'no other version offered while young');
      for (const [selector, size, hit] of view.actions) assert.ok(size >= 44 && hit, selector + ' ' + JSON.stringify(view));
      await b.click('.player-back');
      await b.waitFor(() => !document.querySelector('#player-dialog[open]'));
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

// Measure the actual one-pixel edge. The border and the artwork beneath it are both translucent.
async function edgeContrast(b) {
  await b.evaluate(() => document.querySelector('.prep-body button').scrollIntoView({ block: 'nearest', behavior: 'instant' }));
  await b.waitFor(() => !document.getAnimations().some(a => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity));
  const rect = await b.evaluate(() => {
    const r = document.querySelector('.prep-body button').getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top) };
  });
  const { data } = await b.send('Page.captureScreenshot', { format: 'png',
    clip: { x: rect.x - 32, y: rect.y - 3, width: 65, height: 7, scale: 1 } });
  return b.evaluate(async png => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + png;
    await img.decode();
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.drawImage(img, 0, 0);
    const light = (x, y) => {
      const [r, g, b] = Array.from(ctx.getImageData(x, y, 1, 1).data, n => {
        const c = n / 255;
        return c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4;
      });
      return .05 + .2126 * r + .7152 * g + .0722 * b;
    };
    // Fractional layout can snap the top edge one device pixel either way.
    return [0, 16, 32, 48, 64].map(x => Math.max(...[2, 3, 4].map(y =>
      light(x, y) / Math.max(light(x, y - 1), light(x, y + 1)))));
  }, data);
}

const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(process.env.CS_STATIC_DIR || 'app/static', 'index.html'), 'utf8');
const policy = "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; script-src 'self'; style-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'";
// Compare painted pixels in a strip away from the centred text, with the exact same grain.
async function painted(b, width, height) {
  const sample = async () => (await b.send('Page.captureScreenshot', { format: 'png',
    clip: { x: width - 30, y: Math.floor(height * .35), width: 16, height: 32, scale: 1 } })).data;
  const visible = await sample();
  await b.evaluate(() => { window.sheetImage.style.visibility = 'hidden'; });
  const hidden = await sample();
  return b.evaluate(async (on, off) => {
    window.sheetImage.style.visibility = '';
    const pixels = async data => {
      const image = new Image();
      image.src = 'data:image/png;base64,' + data;
      await image.decode();
      const ctx = document.createElement('canvas').getContext('2d');
      ctx.drawImage(image, 0, 0);
      return ctx.getImageData(0, 0, 16, 32).data;
    };
    const a = await pixels(on), b = await pixels(off);
    return a.reduce((sum, v, i) => sum + Math.abs(v - b[i]), 0) / (16 * 32 * 3);
  }, visible, hidden);
}

const picture = busy => text(`<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080">
  <pattern id="stripes" width="36" height="36" patternUnits="userSpaceOnUse" patternTransform="rotate(35)">
    <rect width="36" height="36" fill="white"/><rect width="12" height="36"/><rect x="12" width="12" height="36" fill="yellow"/>
  </pattern><rect width="100%" height="100%" fill="${busy ? 'url(#stripes)' : '#fafafa'}"/></svg>`, 'image/svg+xml');

for (const [width, height] of [[320, 568], [390, 844], [844, 390], [768, 1024], [1440, 900]]) {
  test('Waiting at ' + width + ': the sheet image paints through Play without a repeat request and the chooser edge clears 3:1', { skip: !chrome() }, async () => {
    const id = 'tt8234657', artPath = '/api/entertainment/art';
    const media = { id: 9, title: 'Film.mp4', kind: 'video', mime: 'video/mp4', mtime: 1, size: 200000000 };
    // At this speed the opening is still over 30 seconds away when the chooser changes.
    const download = { hash: 'a'.repeat(40), phase: 'downloading', progress: .078, dlspeed: 1024000, seeds: 4,
      stream: { media, fraction: .078, need_bytes: 64000000, opening: 65, ready: false },
      wait: { stage: 'downloading', connected: true, peers: 4, seeds: 4, age: 15 } };
    const free = { id, size: media.size, state: 'available', licence: 'CC BY 3.0' };
    let scene, catalog, hold, release, requested, completed, finishFree;
    const fetched = new Promise(resolve => { finishFree = resolve; });
    const noArt = () => scene === 'fallback' || scene === 'details';
    const b = await launch({ viewport: { width, height }, mobile: width < 1000,
      storage: { 'clearstream.rights.sbx-member': '1' },
      answers: {
        '/': { ...text(html, 'text/html'), headers: [{ name: 'Content-Security-Policy', value: policy }] },
        ['/api/entertainment/title/movie/' + id]: () => ({ id, kind: 'movie', title: 'On the way', year: '2020',
          genres: [], episodes: [], backdrop: noArt() ? null : catalog }),
        ['/api/entertainment/availability/movie/' + id]: () => {
          if (completed) return { local: [{ media, position: 0, episodes: [] }], downloads: [] };
          if (scene === 'free') return { local: [], downloads: [], free };
          return { local: [], downloads: scene === 'fresh' ? [] : [download], partial: false };
        },
        ['/api/free/' + id + '/fetch']: async () => { await fetched; return { state: 'ready' }; },
        '/api/media/9/poster': picture(false),
        '/api/media/9/subtitles': [],
        ['/api/entertainment/releases/movie/' + id]: () => new Promise(() => {}), // hold the fresh lookup
        '/api/media/9': media,
        '/api/media/9/display': { title: 'On the way' },
        '/api/playback/9': { position: 0, duration: 0 },
        '/api/media/9/playback-info': { mode: 'direct', duration: 3600, video: { codec: 'h264' }, audio: [] },
        '/api/media/9/stream': () => new Promise(() => {}), // hold the first frame
        [artPath]: async req => {
          if (new URLSearchParams(req.query).get('u') === catalog) requested();
          const response = picture(scene === 'busy');
          if (scene === 'cached') response.headers = [{ name: 'Cache-Control', value: 'public, max-age=3600' }];
          await hold;
          return response;
        },
      },
    });
    try {
      await b.send('Page.addScriptToEvaluateOnNewDocument', { source: `
        window.violations = [];
        addEventListener('securitypolicyviolation', e => window.violations.push(e.violatedDirective));
      ` });
      const requests = () => b.requests.filter(r => r.path === artPath && new URLSearchParams(r.query).get('u') === catalog)
        .map(r => artPath + r.query);
      const completions = width === 390 ? ['library', 'library-poster', 'free'] : [];
      const posters = () => b.requests.filter(r => r.path === '/api/media/9/poster').length;
      for (scene of ['cached', 'relay', 'held', 'busy', 'fallback', 'fresh', ...completions, ...(width === 390 ? ['details'] : [])]) {
        completed = false;
        media.has_poster = scene === 'library-poster' || scene === 'free';
        const initialPosters = posters();
        catalog = 'https://image.tmdb.org/t/p/original/' + scene + '-' + width + '.jpg';
        download.stream.ready = false;
        hold = scene === 'held' ? new Promise(resolve => { release = resolve; }) : null;
        const started = new Promise(resolve => { requested = resolve; });
        if (scene === 'details') await b.send('Emulation.setEmulatedMedia', {
          features: [{ name: 'prefers-reduced-motion', value: 'reduce' }],
        });
        const opened = b.open('?scene=' + scene + '#/title/movie/' + id);
        // The pending image can delay the page load event. Wait until navigation has committed either way.
        await (hold ? Promise.race([started, opened]) : opened);
        const play = '#title-dialog[open] .hero-actions .btn-primary:not(.is-pending):enabled';
        await b.waitFor(sel => !!document.querySelector(sel), {}, play);
        if (scene === 'free') await b.waitFor(() => document.querySelector('.play-hint')?.textContent.includes('Free to watch'));
        if (!noArt()) {
          await b.waitFor(pending => {
            const img = document.querySelector('.title-art');
            if (!img || (!pending && !(img.naturalWidth && img.classList.contains('is-loaded')))) return false;
            window.sheetImage = img;
            return true;
          }, {}, !!hold);
          // Let the sheet's CSS glow reach the network before counting what Play adds.
          await b.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true)))));
          await b.send('Page.captureScreenshot', { format: 'png', clip: { x: 0, y: 0, width: 1, height: 1, scale: 1 } });
        }
        const before = requests();
        if (hold) assert.equal(before.length, 1);
        if (!noArt()) assert.ok(before.length, scene);
        await b.click(play);
        await b.waitFor(expected => document.querySelector('.prep-caption')?.textContent === expected, {},
          scene === 'fresh' ? 'Asking your sources for a copy…' :
            scene === 'free' ? 'Getting the film from the Internet Archive…' : 'Downloading the start…');
        if (hold) {
          assert.deepEqual(requests(), before, 'no wider request while the selected response is held');
          release();
          await opened;
        }
        if (before.length) {
          const shown = await b.evaluate(async () => {
            const art = document.querySelector('.prep-art');
            if (art !== window.sheetImage) return false;
            await art.decode();
            const url = new URL(art.currentSrc);
            return art.naturalWidth > 0 && url.origin === location.origin && url.pathname + url.search;
          });
          assert.equal(shown, before[0], scene);
          const delta = await painted(b, width, height);
          assert.ok(delta > 10, scene + ' painted RGB difference ' + delta);
        } else assert.equal(await b.evaluate(() => !!document.querySelector('.prep-art')), false);
        if (scene !== 'free') {
          // #309: not offered while the wait is young; the quiet style it returns to after a loud spell still clears 3:1.
          assert.equal(await b.evaluate(() => document.querySelector('.prep-body > button').hidden), true, scene + ' chooser offered early');
          await b.evaluate(() => { document.querySelector('.prep-body > button').hidden = false; });
          const ratios = await edgeContrast(b);
          await b.evaluate(() => { document.querySelector('.prep-body > button').hidden = true; });
          assert.ok(ratios.every(n => n >= 3), scene + ' edge ratios ' + JSON.stringify(ratios));
        }
        if (['relay', 'busy', 'fallback'].includes(scene)) {
          // Let a real availability poll promote the chooser. Do not set its class in the test.
          await b.evaluate(() => {
            const now = Date.now;
            Date.now = () => now() + 46000;
          });
          await b.waitFor(() => document.querySelector('.prep-body .btn-secondary')?.textContent ===
            'Taking a while — try another version', { what: 'slow opening offers another version' });
          const late = await edgeContrast(b);
          assert.ok(late.every(n => n >= 3), scene + ' late edge ratios ' + JSON.stringify(late));
        }
        assert.deepEqual(requests(), before, scene + ' must not re-fetch the sheet image');
        if (['relay', 'held', 'cached', ...completions].includes(scene)) {
          if (completions.includes(scene)) {
            completed = true;
            if (scene === 'free') finishFree();
          } else download.stream.ready = true;
          await b.waitFor(() => !!document.querySelector('#player-slot video'), { what: 'handoff before the first frame' });
          assert.ok(await b.evaluate(() => document.querySelector('#player-slot .prep-art') === window.sheetImage &&
            !document.querySelector('#player-slot video').hasAttribute('poster')));
          assert.ok(await painted(b, width, height) > 10, 'the same picture is visible over the loading video');
          assert.deepEqual(requests(), before, scene + ' did not fetch the backdrop again');
          assert.equal(posters(), initialPosters, scene + ' did not fetch the file poster');
        }
        if (scene === 'details') {
          await b.click('.prep-more summary');
          await b.waitFor(() => !!document.querySelector('.prep-more[open]'));
        }
        await b.key('Escape');
        await b.waitFor(() => !document.querySelector('#player-dialog[open]') && !!document.querySelector('#title-dialog[open]:not(.is-covered)'));
        if (before.length) await b.waitFor(() => document.querySelector('.title-hero .title-art.is-loaded') === window.sheetImage);
        if (scene === 'details') {
          // Wait through the end of the press, including its final action redraw.
          await b.waitFor(() => !!document.querySelector('#title-dialog .primary-slot button:enabled:not([aria-busy])'));
          const focused = await b.evaluate(async () => {
            await new Promise(requestAnimationFrame);
            await new Promise(requestAnimationFrame);
            return document.activeElement.matches('#title-dialog[open] .primary-slot .btn-primary:enabled:not([aria-busy])') &&
              document.activeElement.textContent.trim() === 'Play';
          });
          assert.ok(focused, 'Escape from Details returns focus to primary Play');
        }
        assert.deepEqual(await b.evaluate(() => window.violations), []);
        assert.deepEqual(await b.errors(), []);
      }
    } finally { await b.close(); }
  });
}

test('Escape and open another title before the first picture arrives', { skip: !chrome() }, async () => {
  const films = ['First light', 'Second light'].map((title, i) => ({
    id: 'tt823465' + i, kind: 'movie', title, year: '2020', genres: [], episodes: [], match: 'exact',
  }));
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const download = { hash: 'b'.repeat(40), phase: 'downloading', progress: .1, dlspeed: 1024000,
    stream: { media: { id: 10, size: 200000000 }, fraction: .1, need_bytes: 24000000, opening: 80, ready: false },
    wait: { stage: 'downloading', connected: true, peers: 4, age: 15 } };
  const answers = {
    '/api/entertainment/catalog': req => {
      const items = new URLSearchParams(req.query).get('kind') === 'movie' ? films : [];
      return { items, has_more: false, total: items.length, total_exact: true, errors: [], corrected: null };
    },
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
    '/art/first': async () => { await held; return picture(false); },
    '/art/second': text('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="blue"/></svg>', 'image/svg+xml'),
  };
  for (const [i, film] of films.entries()) {
    answers['/api/entertainment/title/movie/' + film.id] = { ...film, backdrop: i ? '/art/second' : '/art/first' };
    answers['/api/entertainment/availability/movie/' + film.id] = { local: [], downloads: [download] };
  }
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers });
  try {
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    await b.open('#/search?q=light');
    await b.click('#search-results .card[aria-label^="First light"]');
    const play = '#title-dialog[open] .primary-slot button:enabled:not(.is-pending)';
    await b.waitFor(sel => !!document.querySelector(sel) && !!document.querySelector('.title-art[src="/art/first"]'), {}, play);
    await b.evaluate(() => document.querySelector('.title-art').addEventListener('load', () => { window.firstLoaded = true; }, { once: true }));
    await b.click(play);
    await b.waitFor(() => !!document.querySelector('#player-dialog[open] .prep-art[src="/art/first"]'));
    await b.key('Escape');
    await b.waitFor(() => !!document.querySelector('#title-dialog[open] .title-art[src="/art/first"]') && !location.hash.includes('watch='));
    await b.key('Escape');
    await b.waitFor(() => !document.querySelector('#title-dialog[open]') && !location.hash.includes('title='));
    await b.click('#search-results .card[aria-label^="Second light"]');
    const glow = () => getComputedStyle(document.querySelector('#title-content'), '::before').backgroundImage;
    await b.waitFor(() => !!document.querySelector('.title-art.is-loaded[src="/art/second"]'));
    const before = await b.evaluate(glow);
    assert.match(before, /\/art\/second/);
    const count = () => b.requests.filter(r => r.path === '/art/first').length;
    assert.equal(count(), 1);
    release();
    await b.waitFor(() => window.firstLoaded, { what: 'late load from the closed sheet' });
    assert.equal(await b.evaluate(glow), before, 'the second title keeps its own glow');
    assert.equal(count(), 1, 'the first image was not requested again as a glow');
    assert.deepEqual(await b.errors(), []);
  } finally { release(); await b.close(); }
});
