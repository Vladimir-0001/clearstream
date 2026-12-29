'use strict';
// Stateful answers for sheet_browser. The fixture owns its media, catalog, transfers and
// saves across browser profiles. No account, listener, app server or downloader is involved.
const assert = require('node:assert/strict');
const { setTimeout: delay } = require('node:timers/promises');
const { execFileSync, spawnSync } = require('node:child_process');
const { channel } = require('node:diagnostics_channel');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { reply, text, chrome, launch, DEFAULTS } = require('./sheet_browser.js');

const probe = spawnSync('ffmpeg', ['-version'], { stdio: 'ignore', timeout: 5000, killSignal: 'SIGKILL' });
if (probe.error?.code === 'ETIMEDOUT') throw probe.error;
const missing = !chrome() ? 'Chrome or Chromium' : probe.status !== 0 ? 'FFmpeg' : null;
const required = { skip: missing && !process.env.VIEWING_REQUIRED ? 'missing ' + missing : false, timeout: 90000 };
const options = { args: ['--disable-background-networking', '--disable-component-update',
  '--host-resolver-rules=MAP * ~NOTFOUND', '--disable-sync'], timeout: 8000 };
const video = '#player-dialog[open] video';

// Each profile owns its abort handler, including the second one for Continue.
// As in viewing_measurements_browser, watch only the synchronous spawn. Before
// the CDP handshake returns, killing that child lets sheet_browser unwind its
// pending calls and remove the profile through its own launch error path.
async function openBrowser(t, answers, hash) {
  t.signal.throwIfAborted();
  const children = channel('child_process');
  let child, browser, closing, timer;
  const remember = ({ process }) => { child = process; };
  const close = () => {
    if (browser) return closing ??= browser.close();
    if (child?.spawnfile === chrome() && child.spawnargs.includes('--remote-debugging-pipe') &&
        child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
  };
  t.after(close);
  // Page.loadEventFired can be lost even after Page.navigate has returned.
  const deadline = new Promise((_, reject) => {
    t.signal.addEventListener('abort', () => {
      reject(t.signal.reason);
      close();
    }, { once: true });
    timer = setTimeout(() => reject(new Error(`Chrome ${browser ? 'navigation' : 'launch'} timed out`)), 15000);
  });
  try {
    let opening;
    children.subscribe(remember);
    try { opening = launch({ ...options, answers }); }
    finally { children.unsubscribe(remember); }
    browser = await Promise.race([opening, deadline]);
    answers[PAGE] = browser; // The copies answer below checks the page it was asked from.
    t.signal.throwIfAborted();
    await Promise.race([browser.open(hash), deadline]);
    return { ...browser, close };
  } catch (error) {
    await close();
    throw error;
  } finally { clearTimeout(timer); }
}

const duration = 200; // Long enough for real Up next and Continue eligibility.
const season = 5;
const show = { id: 'tt0000510', title: 'Sandbox Harbour', kind: 'series', year: '2024',
  genres: [], cast: [], directors: [], episodes: [10, 11, 12].map(episode => ({
    season, episode, title: 'Part ' + episode, released: '2024-01-01',
  })) };
const add = '/api/torrents/from-result';
const availability = '/api/entertainment/availability/series/' + show.id;
const releases = '/api/entertainment/releases/series/' + show.id;
const stream = id => '/api/media/' + id + '/stream';

// Every play asks once, after it started, which other copies exist (Switch copy, #1215: app.js afterStart(askCopies)).
// The fixture answers none, and fails the test through b.unanswered if a play asks before loadeddata/its first frame, or twice
// for one element and src. The app also asks again on decode/sound evidence, Switch copy and Get another copy; no step here
// triggers those, so this check flags every second ask: a future step that triggers one must allow it here.
const PAGE = Symbol('page');
function copiesAnswer(answers) {
  return async req => {
    const page = answers[PAGE];
    let seen;
    try { seen = await page.evaluate(sel => {
      const v = document.querySelector(sel);
      // afterStart fires on loadeddata/playing (or a 15 s fallback): readyState >= 2 is loadeddata, frames may still read 0 then.
      const frames = (v?.getVideoPlaybackQuality?.().totalVideoFrames ?? 0) || (v?.readyState >= 2 ? 1 : 0);
      const again = !!v && v.copiesAsked === v.currentSrc;
      if (v) v.copiesAsked = v.currentSrc;
      return { frames, again };
    }, video); } catch (e) {
      // The harness swallows an answer that throws, so the ask would hang unanswered and the test could still pass.
      page.unanswered.push(`${req.method} ${req.path}${req.query} (copies check failed: ${e.message})`);
      return { copies: [], reasons: [], kept: false };
    }
    if (req.method !== 'GET' || !seen.frames || seen.again) {
      page.unanswered.push(`${req.method} ${req.path}${req.query} (${!seen.frames ? 'before loadeddata or the first frame' : seen.again ? 'a second time for one play' : 'not a GET'})`);
    }
    return { copies: [], reasons: [], kept: false };
  };
}
const clips = new Map(); // Only immutable video bytes are reused between profiles and tests.
function clip(width) {
  if (clips.has(width)) return clips.get(width);
  // Use a file so the WebM has a duration and seek index. Width identifies the
  // actual decoded episode independently of its URL and the player's heading.
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'viewing-'));
  const file = path.join(dir, 'part.webm');
  try {
    execFileSync('ffmpeg', ['-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
      'testsrc=size=' + width + 'x64:rate=8', '-t', String(duration), '-an', '-pix_fmt', 'yuv420p',
      '-filter_threads', '1', '-c:v', 'libvpx', '-threads', '1', '-deadline', 'realtime', '-g', '16', file],
      { timeout: 10000, killSignal: 'SIGKILL' });
    clips.set(width, fs.readFileSync(file));
    return clips.get(width);
  } finally { fs.rmSync(dir, { recursive: true }); }
}

function viewingFixture({ partial = false, brokenNext = false, holdLibrary = false } = {}) {
  const series = partial ? { ...show, episodes: [
    { season, episode: 9, title: 'Part 9', released: '2024-01-01' }, ...show.episodes,
  ] } : show;
  const files = new Map(), saves = new Map();
  const answers = {
    '/api/screens': reply(204),
    '/api/playback/next-up': [],
    ['/api/smart-get/' + show.id]: { enabled: false },
    '/api/torrents/warm': reply(204),
    '/api/entertainment/recommendations': { hero: null, for_you: [] },
    '/api/entertainment/suggest': { movie: [], series: [], library: [] },
    // Cold search (#925) also asks for episodes a caption names; the server answers none for a show's own title.
    '/api/entertainment/episodes': { items: [], ready: true },
    '/api/entertainment/catalog': req => {
      const q = new URLSearchParams(req.query);
      return { items: q.get('kind') === 'series' && q.get('q') === show.title ? [show] : [], corrected: null };
    },
    ['/api/entertainment/title/series/' + show.id]: series,
    ['/api/follows/' + show.id]: { following: false },
    '/api/playback': () => [...saves].filter(([, p]) => p.position >= duration / 10 && p.position < duration * .95)
      .map(([id, p]) => ({ ...files.get(id), ...p, played_at: p.updated_at })),
  };
  for (const episode of (partial ? [9, 10] : [1, 10, 11, 12])) {
    const id = 500 + episode, base = '/api/media/' + id;
    const bytes = clip(80 + 2 * episode);
    const name = show.title + ' S05E' + String(episode).padStart(2, '0') + '.webm';
    const media = { id, kind: 'video', title: name, rel_path: name, mime: 'video/webm',
      browser_playable: true, size: bytes.length, mtime: 1 };
    const display = { kind: 'series', title_id: show.id, title: show.title, season, episode,
      subtitle: 'S5 · E' + episode + ' · Part ' + episode };
    if (episode === 10 && !partial) {
      display.next = { season, episode: 11, media_id: 511, episode_title: 'Part 11' };
      display.next_status = { ...display.next, state: 'ready' };
    }
    if (episode === 11) display.next_status = { season, episode: 12, media_id: 512, state: 'downloading', progress: .6 };
    files.set(id, { media, display });
    answers[base] = media;
    answers[base + '/display'] = display;
    answers[base + '/playback-info'] = { mode: 'direct', duration, video: { codec: 'vp8' }, audio: [], convertible: false };
    answers[base + '/subtitles'] = [];
    answers[base + '/credits'] = { start: 175, guess: null };
    // No marked opening: the server answers null when Skip Intro is off or the episode has no marker.
    answers[base + '/intro'] = reply(200, null);
    answers[base + '/thumbnail'] = text('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="64"/>', 'image/svg+xml');
    answers[base + '/warm'] = reply(204);
    answers[base + '/trickplay.json'] = reply(202);
    answers[base + '/health'] = { status: 'ok' };
    answers[stream(id)] = req => {
      const range = req.headers.Range ?? req.headers.range;
      if (!range) return text(bytes, media.mime);
      const [lo, hi] = range.slice(6).split('-');
      const start = Number(lo), end = Math.min(bytes.length - 1, Number(hi || bytes.length - 1));
      return { ...text(bytes.subarray(start, end + 1), media.mime), status: 206, headers: [
        { name: 'Accept-Ranges', value: 'bytes' },
        { name: 'Content-Range', value: 'bytes ' + start + '-' + end + '/' + bytes.length },
        { name: 'Content-Length', value: String(end - start + 1) },
      ] };
    };
    answers['/api/playback/' + id + '/copies'] = copiesAnswer(answers);
    answers['/api/playback/' + id] = req => {
      if (req.method === 'PUT') saves.set(id, req.body);
      return { duration, position: id === 509 ? duration : 0, ...saves.get(id), server_time: Date.now() / 1000 };
    };
  }

  const libraryUrl = '/api/library?page_size=48';
  let libraryPending = false, releaseLibrary;
  if (holdLibrary) {
    const library = new Promise(resolve => { releaseLibrary = resolve; });
    answers[libraryUrl] = async () => {
      libraryPending = true;
      await library;
      libraryPending = false;
      return DEFAULTS['/api/library'];
    };
  }
  if (brokenNext || holdLibrary) {
    saves.set(510, { duration, position: 170, updated_at: Date.now() / 1000 });
  }
  if (brokenNext) {
    answers['/api/media/511/playback-info'] = { mode: 'unreadable', still_downloading: false, reason: 'Could not read this file.' };
  }

  const choices = [1080, 720].map((resolution, i) => ({
    recommended: !i, label: resolution + 'p', alternates: [],
    release: { provider: 'catalog_index', title: 'Sandbox.Harbour.S05E10.' + resolution + 'p',
      key: (i ? 'b' : 'a').repeat(40), torrent_url: 'fixture-' + resolution, tier_label: resolution + 'p',
      quality: { resolution }, size_bytes: 1e9, compat: { level: 'browser' }, play_rank: i,
      availability: { level: 'good', label: '14 sharing' }, confidence: {} },
  }));
  answers[releases] = req => {
    const q = new URLSearchParams(req.query);
    const exact = q.get('season') === '5' && q.get('episode') === '10';
    return { title: show, target: { season, episode: 10 }, choices: exact ? choices : [],
      complete: true, settled: true, sources: 1, errors: [], packs: [], excluded: {}, queries: [] };
  };
  const added = new Set();
  answers[add] = req => {
    const r = choices.find(c => c.release.torrent_url === req.body?.torrent_url)?.release;
    if (!r || !req.body.attest_rights || req.body.title !== r.title) return reply(422);
    added.add(r.key);
    return reply(201, { ok: true, info_hash: r.key, joined: false, name: r.title });
  };

  let stalled = false, waitingNext = false, releaseNext;
  const pending = new Promise(resolve => { releaseNext = resolve; });
  const [backup, chosen] = choices.map(c => c.release.key);
  const opening = episode => ({ season, episode, media: files.get(500 + episode).media, ready: true, fraction: .6, smooth: true });
  const transfer = (hash, episode) => ({ hash, name: show.title + ' S5 E' + episode, added_by: 'you',
    season, seasons: [season], episodes: [episode], phase: 'downloading', progress: .6, dlspeed: 1e6, stream: opening(episode) });
  const checks = [];
  answers[availability] = async req => {
    const q = new URLSearchParams(req.query), library = q.has('library');
    const downloads = [], local = [];
    if (partial) {
      local.push({ media: files.get(509).media, season, episodes: [9], duration, position: duration, played_at: 1 });
      if (!library && checks.length < 2) {
        // Park the sheet's initial check and Play's later check independently.
        const episode = await new Promise(resolve => checks.push(resolve));
        if (!episode) return reply(503);
        if (episode === 10) local.push({ media: files.get(510).media, season, episodes: [10], duration, position: 0 });
      }
    }
    if (!library && added.has(chosen)) downloads.push({
      ...transfer(chosen, 10), phase: stalled ? 'error' : 'preparing', stream: null, progress: 0, dlspeed: 0,
      label: stalled ? 'Nobody is sharing this copy right now' : 'Getting file details',
      wait: { stage: 'metadata', connected: false, age: stalled ? 21 : 1, dead_after: 20, dead: stalled ? 'no_peers' : null },
    });
    if (added.has(backup)) {
      local.push({ media: files.get(511).media, season, episodes: [11], duration, position: 0 });
      if (!library) {
        // The new pack advertises E1 at the top level, but the file map is authoritative.
        downloads.push({ ...transfer(backup, 10), episodes: [1, 10],
          stream: { ...opening(1), episodes: [opening(1), opening(10)] } });
        if (saves.has(511) && !q.has('hashes')) {
          waitingNext = true;
          await pending;
          downloads.push(transfer('c'.repeat(40), 12));
        }
      }
    }
    const episodes = series.episodes.map(e => {
      const ready = local.find(m => m.episodes.includes(e.episode));
      const getting = downloads.some(d => d.episodes.includes(e.episode));
      return { ...e, status: ready ? 'ready' : getting ? 'downloading' : 'missing', media_ids: ready ? [ready.media.id] : [] };
    });
    const count = status => episodes.filter(e => e.status === status).length;
    return { local, downloads, partial: library, indexing: false, episodes, version: String(added.size) + stalled,
      summary: { ready: count('ready'), missing: count('missing'), downloading: count('downloading'),
        upcoming: 0, unknown: 0, total: episodes.length, complete: false } };
  };
  return { answers, checks, saves, stall: () => { stalled = true; }, waitingNext: () => waitingNext, releaseNext,
    libraryUrl, libraryPending: () => libraryPending, releaseLibrary };
}

// A UI update can precede the corresponding request on the DevTools pipe.
async function received(check, what) {
  const end = Date.now() + 5000;
  while (!check()) {
    if (Date.now() >= end) assert.fail('No ' + what + ' received');
    await delay(20);
  }
}

// sheet_browser serializes this function into Chrome. Replay the same frame
// decisions in Node with small deterministic sequences, without a second timer.
function presentedMotion(sel, saved, replay) {
  let first;
  function sample(frame, src, seeking) {
    if (saved != null) {
      if (first && (seeking || src !== first.src)) throw new Error('Resume interrupted by seek or source change');
      // Chrome can present the opening frame before the initial seek. Do not
      // wait out a wrong start: the first settled nonzero frame must be near
      // the save, even when seeked already fired before we attached.
      if (seeking || (!first && frame.mediaTime === 0 && saved >= 2)) return null;
      if (!first && Math.abs(frame.mediaTime - saved) >= 2) throw new Error('Wrong resume position: ' + frame.mediaTime);
    }
    first ??= { src, time: frame.mediaTime, count: frame.presentedFrames };
    if (frame.mediaTime < first.time + 1) return null;
    return { from: first.time, to: frame.mediaTime, frames: frame.presentedFrames - first.count };
  }
  if (replay) {
    for (const frame of replay) {
      const result = sample(frame, frame.src, frame.seeking);
      if (result) return result;
    }
    return null;
  }
  const v = document.querySelector(sel);
  if (!v || v.paused || v.seeking) return false;
  return new Promise((resolve, reject) => {
    const listeners = new AbortController();
    let pending = false;
    if (saved != null) {
      // An entire seek can occur between consecutive presentation callbacks.
      for (const type of ['seeking', 'seeked', 'emptied', 'loadstart']) {
        v.addEventListener(type, () => {
          if (first && type !== 'seeked') {
            listeners.abort();
            reject(new Error('Resume interrupted by ' + type));
          }
          if (type === 'seeking') pending = true;
          if (type === 'seeked') pending = false;
        }, { signal: listeners.signal });
      }
    }
    const next = (_, frame) => {
      if (listeners.signal.aborted) return;
      try {
        const result = sample(frame, v.currentSrc, pending || v.seeking);
        if (!result) return v.requestVideoFrameCallback(next);
        listeners.abort();
        resolve({ ...result, src: new URL(v.currentSrc).pathname, width: frame.width,
          heading: document.querySelector('#player-sub').innerText });
      } catch (error) { listeners.abort(); reject(error); }
    };
    v.requestVideoFrameCallback(next);
  });
}

function checkResumeFrames() {
  const replay = (...times) => presentedMotion(null, 80, times.map((mediaTime, i) =>
    ({ mediaTime, presentedFrames: i + 1, src: 'E11' })));
  assert.equal(replay(0, 80), null, 'the initial seek is not motion');
  assert.equal(replay(80, 80, 80, 80, 80), null, 'stalled timestamps');
  assert.throws(() => replay(0, 4, 80, 81), /Wrong resume position/);
  assert.throws(() => replay(82), /Wrong resume position/);
  const expected = { from: 80, to: 81, frames: 4 };
  assert.deepEqual(replay(0, 80, 80.25, 80.5, 80.75, 81), expected);
  assert.deepEqual(replay(80, 80.25, 80.5, 80.75, 81), expected);
  const start = { mediaTime: 80, presentedFrames: 1, src: 'E11' };
  for (const change of [{ seeking: true }, { src: 'E12' }]) {
    assert.throws(() => presentedMotion(null, 80, [start, { ...start, ...change }]), /interrupted/);
  }
  console.log('Resume frame controls passed');
}

async function motion(b, id, saved = null) {
  const frames = await b.waitFor(presentedMotion, { what: 'one second of advancing frames on ' + id }, video, saved);
  console.log('motion', frames);
  assert.equal(frames.src, stream(id));
  assert.equal(frames.width, { 509: 98, 510: 100, 511: 102 }[id]);
  assert.equal(frames.heading, 'S5 E' + (id - 500) + ' · Part ' + (id - 500));
  assert.ok(frames.frames >= 4);
  return frames;
}

module.exports = { viewingFixture, show, stream, add, availability, duration, missing, required,
  openBrowser, video, received, motion, checkResumeFrames };
