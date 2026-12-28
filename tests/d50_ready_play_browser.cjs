'use strict';
// Day 50 (bugfinder #295, #296; docs/GET-AND-PLAY.md "Day 50"): a real-iPhone walk added one episode from the title
// sheet's version chooser, the server had its opening a few seconds later, and the phone never offered Play: the
// tapped Download only turned into a grey "Downloading" (the chooser's Play strip sat above the list, off screen).
// A member whose add was refused (409, a file of that name already in the downloads folder) met a dead end.
// The whole web app in headless Chrome at phone size (tests/sheet_browser.js), every answer canned, an 8 s clip as
// the stream; nothing leaves the machine.
// P1  The tester's tap: a chooser opened from the sheet, Download, confirm. Once the opening is here the button where
//     Download was offers Play with how far it is, and its press shows moving pictures from that copy.
// P2  A press that lands in a chooser (the rights question's "Choose another version") adds with Get & play: the
//     dialog's button says so, the add carries play, and the picture starts without another tap.
// P3  An episode row whose download has its opening offers Play at once, with quiet progress ("Downloading · 12%").
// P4  A member's add refused with 409: no error in the dialog; the same press takes the next copy and plays it.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d50_ready_play_browser.cjs. Skipped without Chrome or ffmpeg.
// On the base (CS_STATIC_DIR=<base>/app/static) all four fail: P1 never sees Play where Download was, P2's dialog
// says Download, P3's row says Get & play without progress, P4 shows the refusal in the dialog.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const { launch, chrome, text, reply } = require('./sheet_browser.js');

// A tap lands on what is under the finger, so each click here waits for its target to hold still for two frames and
// to be the element at that point. Two d50 P2 reds at load 17-43 came from clicking a moving target: the title
// sheet's scroll was clamped back about 93 px as the episode's lookup landed, so the point measured for E1's Get & play
// fell on "Get episodes"; and every dialog rises 12 px as it opens (sheet-in), which a small checkbox like the
// rights tick can miss mid-rise.
// The wait steps around a real page jump (the sheet's ~93 px shift as a lookup lands), which UI is fixing with its own
// position test; a pass here is no proof the page holds still.
function steady(b) {
  b.click = async (selector) => {
    const box = await b.waitFor((sel) => new Promise((done) => {
      const el = document.querySelector(sel);
      if (!el) return done(null);
      el.scrollIntoView({ block: 'center' });
      const at = () => { const r = el.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width, h: r.height }; };
      const a = at();
      requestAnimationFrame(() => requestAnimationFrame(() => {
        const z = at(), hit = document.elementFromPoint(z.x, z.y);
        done(z.w && z.h && z.x === a.x && z.y === a.y && hit && (hit === el || el.contains(hit)) ? { x: z.x, y: z.y } : null);
      }));
    }), { what: `a still, uncovered ${selector}` }, selector);
    for (const type of ['mousePressed', 'mouseReleased']) await b.send('Input.dispatchMouseEvent', { type, ...box, button: 'left', clickCount: 1 });
  };
  return b;
}

const skip = (!chrome() && 'no Chrome or Chromium') ||
  (spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status !== 0 && 'no ffmpeg');
const ID = 'tt0000500';
const ep = (n) => ({ season: 1, episode: n, title: `Episode ${n}`, released: '2024-01-01', overview: '' });
const SHOW = { id: ID, kind: 'series', title: 'Sandbox Show', year: '2024', description: 'A test show.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [], episodes: [ep(1), ep(2)] };
const copy = (c, res, rank, size = 1.36e9) => ({ title: `Sandbox.Show.S01E01.${res}p-${c.toUpperCase()}`, provider: 'catalog_index',
  provider_name: 'Test indexer', torrent_url: `tok-${c}`, key: c.repeat(40), tier_label: `${res}p`, member_label: `${res}p`,
  size_bytes: size, quality: { resolution: res }, availability: { level: 'good', label: '14 sharing' },
  compat: { level: 'browser' }, confidence: {}, play_rank: rank });
// B is comparable to A (same picture, a little smaller); BIG (4K, 6 GB) and LOW (720p) are not.
const A = copy('a', 1080, 0), B = copy('b', 1080, 1, 1.2e9), BIG = copy('c', 2160, 2, 6e9), LOW = copy('d', 720, 3, 0.4e9);
const add = '/api/torrents/from-result', stream = '/api/media/510/stream';
const rights = { 'clearstream.rights.sbx-member': '1' };

let clip;
function media() {
  clip ??= execFileSync('ffmpeg', ['-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'testsrc2=s=160x90:r=12',
    '-t', '8', '-an', '-c:v', 'libvpx', '-threads', '1', '-deadline', 'realtime', '-f', 'webm', 'pipe:1']);
  return { id: 510, title: 'S01E01', rel_path: 'S01E01', kind: 'video', mime: 'video/webm', size: clip.length };
}

// `downloading`: the copies already on their way when the sheet opens; `refuse`: titles the add answers 409;
// `others`: the copies beside A; `hereAfter409`: a refusal finds the episode's file already in this member's library.
// `gone`: the 409's detail (a copy the server finds unavailable is not a member refusal).
function fixture({ confident = false, downloading = [], refuse = [], others = [B], hereAfter409 = false,
  gone = 'Files with these names are already in the downloads folder.' } = {}) {
  const m = media();
  const added = new Set(downloading);
  let here = false;
  const dl = (r) => ({ hash: r.key, name: r.title, added_by: 'you', season: 1, seasons: [1], episodes: [1], tracked: true,
    phase: 'downloading', label: 'Downloading', progress: 0.12, dlspeed: 2.2e6, eta: 400,
    stream: { ready: true, fraction: 0.12, smooth: true, media: m } });
  const lookup = (n) => ({ title: { id: ID, kind: 'series', title: SHOW.title }, target: { season: 1, episode: n, label: `S01E0${n}` },
    choices: n === 1 ? [{ recommended: true, label: '1080p', tier: '1080', release: A, alternates: others }] : [],
    packs: [], errors: [], excluded: {}, queries: [], complete: true, settled: true, sources: 1, confident, local: null });
  return {
    [`/api/entertainment/title/series/${ID}`]: SHOW,
    [`/api/follows/${ID}`]: { following: false },
    [`/api/entertainment/releases/series/${ID}`]: (req) => lookup(Number(new URLSearchParams(req.query).get('episode'))),
    [add]: (req) => {
      const r = [A, ...others].find((x) => x.torrent_url === req.body?.torrent_url);
      if (req.method !== 'POST' || !r) return reply(422);
      if (refuse.includes(r.title)) here ||= hereAfter409;
      if (refuse.includes(r.title)) return reply(409, { detail: gone });
      added.add(r);
      return reply(201, { ok: true, info_hash: r.key, joined: false, name: r.title });
    },
    [`/api/entertainment/availability/series/${ID}`]: (req) => {
      if (new URLSearchParams(req.query).has('library')) return { local: [], downloads: [], partial: true };
      const downloads = [...added].map(dl);
      const local = here ? [{ season: 1, episodes: [1], position: 0, media: { ...m, browser_playable: true } }] : [];
      return { partial: false, local, downloads, downloads_error: null, network: null, indexing: false, checked_at: 0,
        version: `v${downloads.length}`,
        episodes: SHOW.episodes.map((e) => ({ ...e, status: e.episode === 1 && here ? 'ready' : e.episode === 1 && downloads.length ? 'downloading' : 'missing',
          media_ids: e.episode === 1 && here ? [510] : [] })),
        summary: { seasons: 1, ready: 0, specials_ready: 0, missing: downloads.length ? 1 : 2, downloading: downloads.length ? 1 : 0,
          upcoming: 0, unknown: 0, total: 2, complete: false } };
    },
    '/api/media/510': m,
    '/api/media/510/display': { season: 1, episode: 1, kind: 'series', title_id: ID, title: SHOW.title, subtitle: 'S1 · E1 · Episode 1' },
    '/api/media/510/playback-info': { mode: 'direct', duration: 8, video: { codec: 'vp8' }, audio: [], convertible: false },
    '/api/media/510/subtitles': [],
    '/api/playback/510': () => ({ position: 0, duration: 8, server_time: Date.now() / 1000 }),
    [stream]: () => (added.size || here ? text(clip, m.mime) : reply(404)),
  };
}

const adds = (b) => b.requests.filter((r) => r.method === 'POST' && r.path === add).map((r) => r.body);
// One second of advancing frames in the open player, from the canned stream.
const frames = (b) => b.waitFor(() => {
  const video = document.querySelector('#player-dialog[open] video');
  if (!video || video.paused) return false;
  return new Promise((resolve) => {
    let first;
    const sample = (_, frame) => {
      first ??= frame;
      if (frame.mediaTime - first.mediaTime < 1) video.requestVideoFrameCallback(sample);
      else resolve({ first, last: frame, src: new URL(video.currentSrc).pathname });
    };
    video.requestVideoFrameCallback(sample);
  });
}, { what: 'one second of advancing video frames', timeout: 20000 });
// The press → first picture, as the phone shows it: until the open player's video has presented a frame.
const firstFrame = (b) => b.waitFor(() => {
  const video = document.querySelector('#player-dialog[open] video');
  return !!video && video.readyState >= 2 && video.currentTime > 0;
}, { what: 'the first picture', timeout: 20000 });
async function sheet(b) {
  await b.open(`#/title/series/${ID}`);
  await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="1:2"]'), { what: 'the episode rows' });
}
// The sheet's own "Other versions (N)" / "Choose a version" link, as the tester opened the chooser (not a press).
async function chooser(b) {
  await b.waitFor(() => [...document.querySelectorAll('#title-dialog[open] button')].some((x) => /^(Other versions|Choose a version)/.test(x.textContent)),
    { what: 'the sheet’s link to the versions' });
  await b.evaluate(() => [...document.querySelectorAll('#title-dialog[open] button')].find((x) => /^(Other versions|Choose a version)/.test(x.textContent)).click());
  await b.waitFor(() => document.querySelector('#title-dialog .chooser .choice-row button:not(:disabled)'), { what: 'the versions' });
}
const said = (b, sel) => b.evaluate((s) => document.querySelector(s)?.textContent.trim() ?? null, sel);
const report = (t, line) => t.diagnostic(line);

test('P1. the tester’s tap: Download in the chooser turns into Play once the opening is here, and it plays', { skip, timeout: 120000 }, async (t) => {
  const b = steady(await launch({ viewport: { width: 390, height: 844 }, mobile: true, storage: rights, answers: fixture(), timeout: 20000 }));
  try {
    await sheet(b);
    await chooser(b);
    await b.click('#title-dialog .chooser .choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the confirm' });
    assert.equal(await said(b, '#release-form button[type=submit]'), 'Download', 'a chooser the viewer opened still downloads');
    await b.click('#release-form button[type=submit]');
    const added = Date.now();
    const play = '#title-dialog .chooser .choice-row button[aria-label^="Play "]';
    await b.waitFor((s) => document.querySelector(s), { what: 'Play where the Download was (before: a grey "Downloading")', timeout: 8000 }, play);
    report(t, `added → Play offered in place: ${Date.now() - added} ms`);
    assert.deepEqual(adds(b).map((x) => [x.title, x.play ?? null]), [[A.title, null]], 'one plain Download');
    const press = Date.now();
    await b.click(play);
    await firstFrame(b);
    report(t, `press → first picture: ${Date.now() - press} ms`);
    const f = await frames(b);
    assert.ok(f.last.presentedFrames > f.first.presentedFrames);
    assert.equal(f.src, stream);
    assert.equal(adds(b).length, 1, 'no second add');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('P2. a press’s chooser adds with Get & play and the picture starts without another tap', { skip, timeout: 120000 }, async (t) => {
  const b = steady(await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: fixture({ confident: true }), timeout: 20000 }));
  try {
    await sheet(b);
    // #1166 r1 (a reviewer's 5/6): the rights question's offer (confidentOffer) reads the episode's cached lookup, so
    // the press waits for it, as the sheet's own link to the versions shows it has arrived: "Other versions (1)" (A
    // with B beside it). "Choose a version" there is the link before the lookup has landed (app.js renderLocal).
    await b.waitFor(() => [...document.querySelectorAll('#title-dialog[open] button')].some((x) => /^Other versions \(1\)/.test(x.textContent)),
      { what: 'the episode’s lookup' });
    await b.click('#title-dialog [data-ep="1:1"] [data-row=get]');
    const other = 'dialog.modal[open] .rights-offer button';
    await b.waitFor((s) => document.querySelector(s), { what: 'the rights question with "Choose another version"' }, other);
    await b.click(other);
    await b.waitFor(() => document.querySelector('#title-dialog .chooser .choice-row button:not(:disabled)'), { what: 'the versions' });
    await b.click('#title-dialog .chooser .choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the confirm' });
    assert.equal(await said(b, '#release-form button[type=submit]'), 'Get & play', 'before: a plain Download');
    await b.click('#release-attest');
    const press = Date.now();
    await b.click('#release-form button[type=submit]');
    await firstFrame(b);
    report(t, `confirm → first picture: ${Date.now() - press} ms`);
    assert.deepEqual(adds(b).map((x) => [x.title, x.play ?? null]), [[A.title, true]], 'one add, with Get & play');
    const f = await frames(b);
    assert.ok(f.last.presentedFrames > f.first.presentedFrames);
    assert.equal(f.src, stream);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('P3. a row whose download has its opening offers Play at once, with quiet progress', { skip, timeout: 120000 }, async (t) => {
  const b = steady(await launch({ viewport: { width: 390, height: 844 }, mobile: true, storage: rights, answers: fixture({ downloading: [A] }), timeout: 20000 }));
  try {
    await sheet(b);
    const row = '#title-dialog [data-ep="1:1"]';
    await b.waitFor((s) => document.querySelector(`${s} .episode-state`)?.textContent.startsWith('Downloading'), { what: 'the row downloading' }, row);
    assert.equal(await said(b, `${row} .episode-state`), 'Downloading · 12%', 'before: "Downloading", no progress');
    assert.equal(await said(b, `${row} [data-ep-action]`), 'Play', 'before: "Get & play", as if nothing were here');
    assert.equal(await b.evaluate((s) => document.querySelector(`${s} [data-ep-action]`).getAttribute('aria-label'), row), 'Play S1 E1 Episode 1');
    const press = Date.now();
    await b.click(`${row} [data-ep-action]`);
    await firstFrame(b);
    report(t, `row press → first picture: ${Date.now() - press} ms`);
    const f = await frames(b);
    assert.ok(f.last.presentedFrames > f.first.presentedFrames);
    assert.equal(f.src, stream);
    assert.deepEqual(adds(b), [], 'nothing added: the copy on its way plays');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('P4a. a member’s refused add is no dead end: the next comparable copy is taken and plays', { skip, timeout: 120000 }, async (t) => {
  const b = steady(await launch({ viewport: { width: 390, height: 844 }, mobile: true, storage: rights, answers: fixture({ refuse: [A.title] }), timeout: 20000 }));
  try {
    await sheet(b);
    await chooser(b);
    await b.click('#title-dialog .chooser .choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the confirm' });
    const press = Date.now();
    await b.click('#release-form button[type=submit]');
    await b.waitFor(() => !document.querySelector('#release-dialog[open]') || document.querySelector('#release-error').textContent,
      { what: 'the dialog closed or an error' });
    assert.equal(await said(b, '#release-error'), '', 'before: the refusal, and nothing else to tap');
    await firstFrame(b);
    report(t, `refused confirm → first picture: ${Date.now() - press} ms`);
    assert.deepEqual(adds(b).map((x) => [x.title, x.play ?? null]), [[A.title, null], [B.title, true]], 'the refused copy is not asked again');
    const f = await frames(b);
    assert.ok(f.last.presentedFrames > f.first.presentedFrames);
    assert.equal(f.src, stream);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// The lead's P4 bar: never quietly something much bigger or worse; with nothing comparable, one sentence and a button that works.
test('P4b. with only a much bigger or worse copy left, a refused add says so plainly and Choose a version works', { skip, timeout: 120000 }, async (t) => {
  const b = steady(await launch({ viewport: { width: 390, height: 844 }, mobile: true, storage: rights,
    answers: fixture({ refuse: [A.title], others: [BIG, LOW] }), timeout: 20000 }));
  try {
    await sheet(b);
    await chooser(b);
    await b.click('#title-dialog .chooser .choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the confirm' });
    await b.click('#release-form button[type=submit]');
    const words = await b.waitFor(() => document.querySelector('#player-dialog[open] .prep-caption')?.textContent,
      { what: 'the one plain sentence (before: the refusal and nothing to tap)' });
    report(t, `said: ${words}`);
    assert.equal(words, 'That copy is already in the downloads folder, and no similar copy is left to get instead.');
    assert.deepEqual(adds(b).map((x) => x.title), [A.title], 'neither the 6 GB 4K copy nor the 720p one was fetched');
    const choose = await b.evaluate(() => [...document.querySelectorAll('#player-dialog[open] button')].map((x) => x.textContent.trim()));
    assert.ok(choose.includes('Choose a version'), `a button to go on: ${choose}`);
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog[open] button')].find((x) => x.textContent.trim() === 'Choose a version').click());
    await b.waitFor(() => !document.querySelector('#player-dialog[open]') &&
      document.querySelector('#title-dialog[open] .chooser .choice-row button:not(:disabled)'), { what: 'the versions, open again' });
    assert.deepEqual(adds(b).length, 1);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// #1166 r1 nit (a): only the member refusal takes the fallback; another 409 keeps its own words and fetches nothing else.
test('P4d. a 409 that is not the member refusal shows its own words and gets nothing else', { skip, timeout: 120000 }, async (t) => {
  const b = steady(await launch({ viewport: { width: 390, height: 844 }, mobile: true, storage: rights,
    answers: fixture({ refuse: [A.title], gone: 'This copy is unavailable.' }), timeout: 20000 }));
  try {
    await sheet(b);
    await chooser(b);
    await b.click('#title-dialog .chooser .choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the confirm' });
    await b.click('#release-form button[type=submit]');
    const words = await b.waitFor(() => document.querySelector('#release-dialog[open] #release-error')?.textContent.trim(),
      { what: 'the server’s own words (before: “already in the downloads folder”)' });
    report(t, `said: ${words}`);
    assert.match(words, /unavailable/);
    assert.doesNotMatch(words, /downloads folder/);
    assert.equal(await b.evaluate(() => !!document.querySelector('#player-dialog[open]')), false, 'nothing plays');
    assert.deepEqual(adds(b).map((x) => x.title), [A.title], 'no other copy was fetched');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('P4c. a refused add whose files are already this member’s plays them, with no other add', { skip, timeout: 120000 }, async (t) => {
  const b = steady(await launch({ viewport: { width: 390, height: 844 }, mobile: true, storage: rights,
    answers: fixture({ refuse: [A.title], hereAfter409: true }), timeout: 20000 }));
  try {
    await sheet(b);
    await chooser(b);
    await b.click('#title-dialog .chooser .choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the confirm' });
    const press = Date.now();
    await b.click('#release-form button[type=submit]');
    await firstFrame(b);
    report(t, `refused confirm → first picture (own file): ${Date.now() - press} ms`);
    assert.deepEqual(adds(b).map((x) => x.title), [A.title], 'the file already here plays; nothing else is fetched');
    const f = await frames(b);
    assert.ok(f.last.presentedFrames > f.first.presentedFrames);
    assert.equal(f.src, stream);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
