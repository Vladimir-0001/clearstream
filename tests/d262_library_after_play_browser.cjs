'use strict';
// Bugfinder #262 (docs/STREAMING.md "Bugfinder #262: the Library after the player"), in real Chrome with a real HLS film,
// as tests/d41_back_fresh_browser.cjs does for Home. On the test iPhone (live 0f83c2e) an episode played from the
// Library ended, the next began, and the Library under the player still said the first one's old "42 min left" after
// the close: the close (and the app's return) redrew Home's Continue row but never the Library's, so the Library kept
// the list it drew before the play.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d262_library_after_play_browser.cjs. Skipped without Chrome or ffmpeg.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome, reply } = require('./sheet_browser.js');

const haveFfmpeg = spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status === 0;
const skip = (!chrome() && 'no Chrome or Chromium') || (!haveFfmpeg && 'no ffmpeg');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const DURATION = 90;
const SAVED = 10;
const MEDIA = { id: 1, title: 'Fixture.Film.mkv', rel_path: 'Films/Fixture.Film.mkv', kind: 'video', size: 2e6, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true, downloading: null,
  audio: [{ codec: 'aac', channels: 1 }] };

// The film (a test pattern, a key frame every second, a tone), cut from a session's start as the NAS's remux does.
function fixture(duration = DURATION) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d262-'));
  const film = path.join(dir, 'film.mp4');
  const ff = (args) => execFileSync('ffmpeg', ['-v', 'error', '-y', ...args], { stdio: 'pipe' });
  ff(['-f', 'lavfi', '-i', `testsrc=size=160x90:rate=15:duration=${duration}`, '-f', 'lavfi', '-i', `sine=frequency=440:duration=${duration}`,
    '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-g', '15', '-keyint_min', '15', '-sc_threshold', '0', '-b:v', '60k',
    '-c:a', 'aac', '-b:a', '24k', '-shortest', film]);
  const cuts = new Map();
  const cut = (start) => {
    if (cuts.has(start)) return cuts.get(start);
    const out = path.join(dir, `s${start}`);
    fs.mkdirSync(out);
    ff(['-ss', String(start), '-i', film, '-c', 'copy', '-f', 'hls', '-hls_time', '4', '-hls_playlist_type', 'vod', '-hls_segment_type', 'fmp4',
      '-hls_fmp4_init_filename', 'init.mp4', '-hls_segment_filename', path.join(out, 'seg%d.m4s'), path.join(out, 'index.m3u8')]);
    cuts.set(start, out);
    return out;
  };
  return { cut, drop: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

// The NAS: one film under way at 0:10, in the Library and its Continue watching shelf. Its watch point changes only
// when a PUT is answered, and every PUT is held until the test lets them through, as in d41_back_fresh_browser.
function nas(files) {
  const point = { position: SAVED, duration: DURATION, updated_at: Date.now() / 1000 - 3600 };
  const held = [], puts = [], reads = [];
  const bytes = (file, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw: fs.readFileSync(file), type });
  const row = () => ({ media: MEDIA, position: point.position, duration: DURATION, played_at: point.updated_at, updated_at: point.updated_at,
    display: { title: 'Fixture Film', kind: 'movie' } });
  const library = () => {
    reads.push(point.position);
    return { total: 1, page: 1, page_size: 24, errors: [], downloads_available: true, stats: { series: 0, movies: 1, contributors: [] },
      items: [{ key: 'movie:1', kind: 'movie', name: 'Fixture Film', year: '2020', title: null, file_count: 1, size: 2e6, mtime: 1,
        added_by: [], resume: { media: MEDIA, position: point.position, duration: DURATION, display: { title: 'Fixture Film', kind: 'movie' } },
        files: [{ media: MEDIA }], summary: { ready: 1, missing: 0 } }] };
  };
  const answers = new Proxy({
    '/api/library': library,
    '/api/playback': () => [row()],
    '/api/playback/next-up': [],
    '/api/media/1': MEDIA, '/api/media/1/playback-info': INFO,
    '/api/playback/1': (req) => {
      if (req.method !== 'PUT') return { ...point, server_time: Date.now() / 1000 };
      puts.push(req.body.position);
      return new Promise((resolve) => held.push(() => {
        if (req.body.observed_at >= point.updated_at) Object.assign(point, { position: req.body.position, updated_at: req.body.observed_at });
        resolve(reply(204));
      }));
    },
    '/api/media/1/hls': (req) => {
      const start = Math.floor(Number(new URLSearchParams(req.query).get('start')) || 0);
      files.cut(start);
      return { session: `s${start}`, playlist: `/api/media/hls/s${start}/index.m3u8`, start, timeline: 'vod' };
    },
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      const m = /^\/api\/media\/hls\/s(\d+)(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[2]) return reply(204); // the session's DELETE
      if (m[2] === 'stats') return {};
      const file = path.join(files.cut(Number(m[1])), m[2]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return bytes(file, m[2].endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : m[2].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, puts, reads, point, release: () => held.splice(0).forEach((go) => go()) };
}

// The Library's Continue watching: how far along its card's bar shows the film.
const shown = () => {
  const bar = document.querySelector('#library-grid .library-continue .resume-bar span');
  return bar ? parseFloat(bar.style.width) : null;
};
const CARD = '#library-grid .library-continue button.card';

test('Back from the player to the Library: its Continue card shows the point just watched once the close\'s save lands', { skip, timeout: 120000 }, async () => {
  const files = fixture();
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.open('#/library');
    await b.waitFor((sel) => document.querySelector(sel), { what: 'the Library\'s Continue card' }, CARD);
    const before = await b.evaluate(shown);
    assert.ok(Math.abs(before - (100 * SAVED) / DURATION) < 1, `the Library shows 0:10 of 1:30 (${before}%)`);
    await wait(500);
    await b.evaluate((sel) => document.querySelector(sel).click(), CARD);
    await b.waitFor(() => document.querySelector('#player-dialog[open] video'), { what: 'the player' });
    await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true, awaitPromise: true });
    await b.waitFor(() => { const v = document.querySelector('#player-dialog video'); return v && !v.paused && v.currentTime > 14; },
      { what: 'the film playing 14 s on', timeout: 30000 });
    await b.key('Escape');
    await b.waitFor(() => !document.querySelector('#player-dialog').open, { what: 'the player closed' });
    // The close takes the player's ?watch=1 out of the address a moment after the dialog shuts.
    await b.waitFor(() => location.hash === '#/library', { what: 'the Library under the player (#/library)' });
    await wait(500);
    assert.ok(server.puts.length >= 1, 'the close saved its point');
    // The NAS answers the close's save now; the Library must come to show it without another press.
    server.release();
    await wait(300);
    server.release(); // a save the first answer let through
    const want = (100 * server.point.position) / DURATION;
    assert.ok(server.point.position > SAVED + 10, `the NAS has the point: ${server.point.position}`);
    let now = null;
    for (let i = 0; i < 30 && !(Math.abs((now = await b.evaluate(shown)) - want) < 1); i++) await wait(100);
    assert.ok(Math.abs(now - want) < 1, `the Library's Continue card shows ${now}% (the NAS has ${want.toFixed(1)}%): before, it kept the 0:10 it drew before the play (${before.toFixed(1)}%); Library reads: ${server.reads.join(', ')}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});

// Walk 2: a Library search that matched nothing, Home, then the Library again. Until the new answer came, the page
// still showed what it drew last ("0 titles match", no titles). Now: the loading look, then the titles.
test('the Library opened again shows its loading look, not the last search\'s "0 titles match"', { skip: !chrome() && 'no Chrome or Chromium', timeout: 60000 }, async () => {
  const gate = [];
  const ITEM = { key: 'movie:1', kind: 'movie', name: 'Fixture Film', year: '2020', title: null, file_count: 1, size: 2e6, mtime: 1,
    added_by: [], resume: null, files: [{ media: MEDIA }], summary: { ready: 1, missing: 0 } };
  const answer = (items) => ({ total: items.length, page: 1, page_size: 24, errors: [], downloads_available: true,
    stats: { series: 0, movies: 1, contributors: [] }, items });
  const b = await launch({ timeout: 30000, answers: {
    '/api/library': (req) => (new URLSearchParams(req.query).get('q') ? answer([]) : new Promise((go) => gate.push(() => go(answer([ITEM]))))),
  } });
  try {
    await b.open('#/library?q=nothing');
    await b.waitFor(() => /0 titles match/.test(document.querySelector('#library-status').textContent), { what: 'the search\'s "0 titles match"' });
    await b.evaluate(() => { location.hash = '#/home'; });
    await b.waitFor(() => document.body.dataset.view === 'home', { what: 'Home' });
    await b.evaluate(() => { location.hash = '#/library'; });
    await b.waitFor(() => document.body.dataset.view === 'library', { what: 'the Library' });
    await wait(300);
    const waiting = await b.evaluate(() => ({ status: document.querySelector('#library-status').textContent,
      busy: document.querySelector('#library-grid').getAttribute('aria-busy') }));
    assert.doesNotMatch(waiting.status, /titles? match/, `before its answer the Library said "${waiting.status}"`);
    assert.equal(waiting.busy, 'true', 'the Library shows it is loading');
    assert.ok(gate.length >= 1, 'the Library asked for the whole list');
    gate.splice(0).forEach((go) => go());
    await b.waitFor(() => document.querySelector('#library-grid .collection-section'), { what: 'the titles' });
    assert.equal(await b.evaluate(() => document.querySelector('#library-status').textContent), '');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// #1110 r1 (the desk, M1): the player's own saves for the file it opened ask for nothing; the Library under it was
// drawn for this play. Before, the first save of every play from the Library forgot Home's reads and drew the grid again
// while the film was still buffering.
test('saves for the file the player opened while it covers the Library ask for no Library', { skip, timeout: 120000 }, async () => {
  const files = fixture();
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.open('#/library');
    await b.waitFor((sel) => document.querySelector(sel), { what: 'the Library\'s Continue card' }, CARD);
    await wait(500);
    const readsBefore = server.reads.length;
    await b.evaluate((sel) => document.querySelector(sel).click(), CARD);
    await b.waitFor(() => document.querySelector('#player-dialog[open] video'), { what: 'the player' });
    await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true, awaitPromise: true });
    await b.waitFor(() => { const v = document.querySelector('#player-dialog video'); return v && !v.paused && v.currentTime > 14; },
      { what: 'the film playing 14 s on', timeout: 30000 });
    for (let i = 0; i < 100 && !server.puts.length; i++) await wait(100);
    assert.ok(server.puts.length >= 1, 'the player saved a point while playing');
    server.release();
    const puts = server.puts.length;
    for (let i = 0; i < 120 && server.puts.length === puts; i++) await wait(100);
    server.release();
    await wait(1000);
    assert.equal(server.reads.length, readsBefore, `no Library read under the player for its own file's saves (reads: ${server.reads.join(', ')})`);
    assert.ok(await b.evaluate(() => document.querySelector('#player-dialog').open), 'the player is still open');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});

// The reported bug's own path: an episode played from the Library ends, the next starts by itself (the player's
// "ended": playNext(true), the dialog stays open), and its first saved point asks for the Library under the player
// once, so the Continue card names the new episode before the close.
const EP_DURATION = 130; // autoplay at the end needs an episode longer than 2 min
function showNas(files) {
  const media = (id) => ({ id, title: `Fixture.Show.S01E0${id}.mkv`, rel_path: `Shows/Fixture Show/Fixture.Show.S01E0${id}.mkv`, kind: 'video',
    size: 2e6, mime: 'video/x-matroska', mtime: 1 });
  const points = { 1: { position: EP_DURATION - 22, updated_at: Date.now() / 1000 - 3600 }, 2: null };
  const held = [], puts = [], reads = [], log = [];
  const bytes = (file, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw: fs.readFileSync(file), type });
  // As the NAS: a file watched to its end is no resume point; the episode after it is.
  const latest = () => (points[2] && (points[1].position >= EP_DURATION - 5 || points[2].updated_at > points[1].updated_at) ? 2 : 1);
  const resume = () => { const id = latest(); return { media: media(id), position: points[id].position, duration: EP_DURATION, season: 1, episodes: [id],
  }; };
  const answers = new Proxy({
    '/api/library': () => {
      reads.push(latest());
      return { total: 1, page: 1, page_size: 24, errors: [], downloads_available: true, stats: { series: 1, movies: 0, contributors: [] },
        items: [{ key: 'series:fixture', kind: 'series', name: 'Fixture Show', year: '2020', title: null, file_count: 2, size: 4e6, mtime: 1,
          added_by: [], resume: resume(), files: [1, 2].map((id) => ({ media: media(id), season: 1, episodes: [id] })), summary: { ready: 2, missing: 0 } }] };
    },
    // Library and Home now share the playback shelf. Read the latest saved episode on each request.
    '/api/playback': () => [{ ...resume(), display: {
      kind: 'series', title: 'Fixture Show', subtitle: `S1 · E${latest()}`,
    } }],
    '/api/playback/next-up': [],
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      let m = /^\/api\/media\/([12])(\/[a-z-]+)?$/.exec(route);
      if (m) {
        const id = Number(m[1]);
        if (!m[2]) return media(id);
        if (m[2] === '/playback-info') return { ...INFO, duration: EP_DURATION };
        if (m[2] === '/display') return { title: 'Fixture Show', kind: 'episode', season: 1, episode: id,
          next: id === 1 ? { season: 1, episode: 2, media_id: 2, title: 'Fixture Show', episode_title: 'Two' } : null };
        if (m[2] === '/hls') return (req) => {
          const start = Math.floor(Number(new URLSearchParams(req.query).get('start')) || 0);
          files.cut(start);
          return { session: `s${start}`, playlist: `/api/media/hls/s${start}/index.m3u8`, start, timeline: 'vod' };
        };
        return undefined;
      }
      m = /^\/api\/playback\/([12])$/.exec(route);
      if (m) return (req) => {
        const id = Number(m[1]);
        if (req.method !== 'PUT') return { ...(points[id] ?? { position: 0 }), duration: EP_DURATION, server_time: Date.now() / 1000 };
        puts.push(id);
        return new Promise((resolve) => held.push(() => {
          log.push(`${id}@${req.body.position.toFixed(1)}/${(req.body.observed_at % 1000).toFixed(2)}`);
          points[id] = { position: req.body.position, updated_at: req.body.observed_at };
          resolve(reply(204));
        }));
      };
      m = /^\/api\/media\/hls\/s(\d+)(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[2]) return reply(204);
      if (m[2] === 'stats') return {};
      const file = path.join(files.cut(Number(m[1])), m[2]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return bytes(file, m[2].endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : m[2].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, puts, reads, log, release: () => held.splice(0).forEach((go) => go()) };
}

test('the next episode starting by itself over the Library: its first save asks for the Library once, and the card names it', { skip, timeout: 150000 }, async () => {
  const files = fixture(EP_DURATION);
  const server = showNas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  const named = () => document.querySelector('#library-grid .library-continue button.card')?.textContent ?? '';
  try {
    await b.open('#/library');
    await b.waitFor((sel) => document.querySelector(sel), { what: 'the Library\'s Continue card' }, CARD);
    assert.match(await b.evaluate(named), /E1/, 'the card names episode 1 before the play');
    await wait(500);
    await b.evaluate((sel) => document.querySelector(sel).click(), CARD);
    await b.waitFor(() => document.querySelector('#player-dialog[open] video'), { what: 'the player' });
    await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true, awaitPromise: true });
    // Episode 1's saves are let through as they come: they ask for no Library (M1).
    const readsBefore = server.reads.length;
    for (let i = 0; i < 600 && !server.puts.includes(2); i++) { server.release(); await wait(100); }
    assert.ok(server.puts.includes(2), `episode 2 started by itself and saved its point (saves: ${server.puts.join(', ')})`);
    assert.equal(server.reads.length, readsBefore, `episode 1's saves asked for no Library (reads: ${server.reads.join(', ')})`);
    assert.ok(await b.evaluate(() => document.querySelector('#player-dialog').open), 'the player stayed open for episode 2');
    server.release();
    for (let i = 0; i < 40 && server.reads.length === readsBefore; i++) await wait(100);
    assert.equal(server.reads.length, readsBefore + 1, `episode 2's first save asked for the Library once (reads: ${server.reads.join(', ')})`);
    let card = '';
    for (let i = 0; i < 50 && !/E2/.test(card = await b.evaluate(named)); i++) await wait(100);
    assert.match(card, /E2/, `the Library under the player names episode 2 (reads: ${server.reads.join(', ')}; saves: ${server.log.join(' ')})`);
    // Later saves of episode 2 ask for nothing more.
    const puts = server.puts.length;
    for (let i = 0; i < 120 && server.puts.length === puts; i++) await wait(100);
    server.release();
    await wait(800);
    assert.equal(server.reads.length, readsBefore + 1, `one read per file (reads: ${server.reads.join(', ')})`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});

// The lead's review of #1110: typing in the Library's search keeps the titles on screen and swaps once per answer; the
// loading look only for an answer slower than 400 ms; an old "0 titles match" goes at once.
function typingLibrary(delay) {
  const names = ['Alpha Film', 'Alpine Film', 'Beta Film'];
  const item = (name, i) => ({ key: `movie:${i + 1}`, kind: 'movie', name, year: '2020', title: null, file_count: 1, size: 2e6, mtime: 1,
    added_by: [], resume: null, files: [{ media: { ...MEDIA, id: i + 1 } }], summary: { ready: 1, missing: 0 } });
  const asked = [];
  return { asked, answers: { '/api/library': (req) => {
    const q = (new URLSearchParams(req.query).get('q') || '').toLowerCase();
    asked.push(q);
    const items = names.map(item).filter((g) => g.name.toLowerCase().includes(q));
    const body = { total: items.length, page: 1, page_size: 24, errors: [], downloads_available: true,
      stats: { series: 0, movies: 3, contributors: [] }, items };
    return new Promise((go) => setTimeout(() => go(body), q ? delay : 0));
  } } };
}
// Every change to the grid from now on: titles drawn, the loading look, or anything else; and every status line.
const watchGrid = () => {
  window.__drawn = [];
  const grid = document.querySelector('#library-grid'), status = document.querySelector('#library-status');
  new MutationObserver((records) => {
    for (const r of records) {
      if (r.target === grid && r.addedNodes.length) {
        const added = [...r.addedNodes];
        window.__drawn.push(added.some((n) => n.classList?.contains('is-skeleton')) ? 'loading'
          : added.some((n) => n.classList?.contains('collection-section')) ? 'titles' : 'other');
      } else if (r.target === grid && r.removedNodes.length && grid.children.length === 0) window.__drawn.push('blank');
    }
  }).observe(grid, { childList: true });
  new MutationObserver(() => window.__drawn.push(`status:${status.textContent}`)).observe(status, { childList: true, characterData: true, subtree: true });
};
const typeIn = (text) => {
  const q = document.querySelector('#library-q');
  q.value = text;
  q.dispatchEvent(new Event('input', { bubbles: true }));
};

test('typing in the Library\'s search with quick answers (100 ms): the titles stay and swap once per letter, no loading look', { skip: !chrome() && 'no Chrome or Chromium', timeout: 60000 }, async () => {
  const lib = typingLibrary(100);
  const b = await launch({ timeout: 30000, answers: lib.answers });
  try {
    await b.open('#/library');
    await b.waitFor(() => document.querySelectorAll('#library-grid .collection-section').length, { what: 'the titles' });
    await b.evaluate(watchGrid);
    for (const text of ['a', 'al', 'alp']) {
      await b.evaluate(() => { window.__drawn = []; });
      await b.evaluate(typeIn, text);
      await wait(900); // the 300 ms pause after a letter, the 100 ms answer, and room to spare
      const drawn = await b.evaluate(() => window.__drawn);
      const grid = drawn.filter((d) => !d.startsWith('status:'));
      assert.ok(!grid.includes('loading') && !grid.includes('blank'), `"${text}": no loading look and no blank page while the titles were on screen (${drawn.join(' | ')})`);
      assert.ok(grid.length <= 1, `"${text}": at most one swap of the titles (${drawn.join(' | ')})`);
      assert.ok(!drawn.some((d) => /Loading/.test(d)), `"${text}": no loading words (${drawn.join(' | ')})`);
    }
    assert.match(await b.evaluate(() => document.querySelector('#library-status').textContent), /^2 titles match$/);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('typing in the Library\'s search with a slow answer (1.5 s): the loading look past 400 ms, then the titles; an old "0 titles match" goes at once', { skip: !chrome() && 'no Chrome or Chromium', timeout: 60000 }, async () => {
  const lib = typingLibrary(1500);
  const b = await launch({ timeout: 30000, answers: lib.answers });
  try {
    await b.open('#/library');
    await b.waitFor(() => document.querySelectorAll('#library-grid .collection-section').length, { what: 'the titles' });
    await b.evaluate(watchGrid);
    await b.evaluate(typeIn, 'al');
    await wait(300 + 250); // the pause after typing, then under 400 ms of waiting
    assert.ok(await b.evaluate(() => document.querySelectorAll('#library-grid .collection-section').length), 'under 400 ms the titles are still there');
    await wait(400);
    assert.ok(await b.evaluate(() => document.querySelector('#library-grid .is-skeleton')), 'past 400 ms the loading look shows');
    await b.waitFor(() => /2 titles match/.test(document.querySelector('#library-status').textContent), { what: 'the answer', timeout: 5000 });
    assert.ok(await b.evaluate(() => document.querySelectorAll('#library-grid .collection-section').length), 'then the titles');
    // Nothing matches, then another letter: the old "0 titles match" goes at once, not after the slow answer.
    await b.evaluate(typeIn, 'zz');
    await b.waitFor(() => /0 titles match/.test(document.querySelector('#library-status').textContent), { what: '"0 titles match"', timeout: 5000 });
    await b.evaluate(typeIn, 'zzz');
    await wait(300 + 100);
    assert.doesNotMatch(await b.evaluate(() => document.querySelector('#library-status').textContent), /titles? match/,
      'the old "0 titles match" went before the new answer');
    assert.ok(!(await b.evaluate(() => document.querySelector('#library-grid .empty'))), 'and its empty page with it');
    await b.waitFor(() => /0 titles match/.test(document.querySelector('#library-status').textContent), { what: 'the new answer', timeout: 5000 });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
