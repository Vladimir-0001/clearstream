// Day 37 owner report (docs/STREAMING.md "Subtitles in Picture in Picture"). The player draws its words in the page
// (.player-subs), and a PiP window shows the video element only. The whole real web app in headless Chrome
// (tests/sheet_browser.js) at phone size: a track chosen with a 1 s nudge, PiP entered through WebKit's presentation
// modes (an iPhone) and through the standard API (Chrome), and the words must reach the element's own text track, the
// thing a PiP window draws, on the same clock and nudge; leaving PiP puts them back in the page only. Run:
// LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_pip_subtitles.cjs. Skipped without Chrome or Chromium.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome, text, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 5844, video: { codec: 'h264' }, convertible: true, language: 'en',
  audio: [{ codec: 'aac', channels: 2, language: 'en' }] };
// A from 0 s to 2 s, B from 1 s to 3 s. The film is paused at 0:00; with the words 1 s earlier (the nudge, shift 1),
// A and B both show at 0:00, and the element's track carries A at 0–1 s and B at 0–2 s.
const VTT = 'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine A\n\n00:00:01.000 --> 00:00:03.000\nLine B & co\n';
// The 2 s black 32×18 WebM of tests/d29_pip.cjs: the element needs real metadata (and a first frame for the chosen track).
// pragma: allowlist nextline secret
const WEBM = 'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAKIEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHGTbuMU6uEElTDZ1OsggEQTbuMU6uEHFO7a1OsggJy7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmoCrXsYMPQkBNgIRMYXZmV0GETGF2ZkSJiECfQAAAAAAAFlSua8WuAQAAAAAAADzXgQFzxYgAAAAAAAAAAZyBACK1nIN1bmSGhVZfVlA4g4EBI+ODhAvrwgDgAQAAAAAAAAmwgSC6gRKagQISVMNn33NzAQAAAAAAAFVjwItjxYgAAAAAAAAAAWfIAQAAAAAAABhFo4dFTkNPREVSRIeLTGF2YyBsaWJ2cHhnyKJFo4hEVVJBVElPTkSHlDAwOjAwOjAyLjAwMDAwMDAwMAAAH0O2dUD454EAo6SBAACAMAIAnQEqIAASAABHCIWFiIWEiAICAAeQ88nA/v+rUICjlYEAyACxAQABEBAAGAAYWC/0AAhwAKOVgQGQALEBAAEQEAAYABhYL/QACHAAo5WBAlgAsQEAARAQABgAGFgv9AAIcACjlYEDIACxAQABEBAAGAAYWC/0AAhwAKOVgQPoALEBAAEQEAAYABhYL/QACHAAo5WBBLAAsQEAARAQABgAGFgv9AAIcACjlYEFeACxAQABEBAUYABhYL/QACHAAKOVgQZAALEBAAEQEAAYABhYL/QACHAAo5WBBwgAsQEAARAQABgAGFgv9AAIcAAcU7trkbuPs4EAt4r3gQHxggF08IED';
const FILE = `(() => {
  const url = 'data:video/webm;base64,${WEBM}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
})();`;
// PiP as each browser reports it: WebKit's presentation mode and its change event (an iPhone, iPad or Mac Safari), or
// the standard API's pictureInPictureElement and enter/leave events (Chrome). `none`: no PiP API at all (an iPhone
// whose WebKit path is unavailable, an older browser); `notracks`: WebKit PiP, but the element can't add a text track.
const PIP = {
  webkit: `(() => {
    let mode = 'inline';
    HTMLVideoElement.prototype.webkitSupportsPresentationMode = function (m) { return m === 'picture-in-picture' && !!this.currentSrc; };
    Object.defineProperty(HTMLVideoElement.prototype, 'webkitPresentationMode', { configurable: true, get: () => mode });
    HTMLVideoElement.prototype.webkitSetPresentationMode = function (m) { mode = m; this.dispatchEvent(new Event('webkitpresentationmodechanged')); };
  })();`,
  standard: `(() => {
    let inPip = null;
    Object.defineProperty(Document.prototype, 'pictureInPictureEnabled', { configurable: true, get: () => true });
    Object.defineProperty(Document.prototype, 'pictureInPictureElement', { configurable: true, get: () => inPip });
    HTMLVideoElement.prototype.requestPictureInPicture = function () { inPip = this; this.dispatchEvent(new Event('enterpictureinpicture')); return Promise.resolve({}); };
    Document.prototype.exitPictureInPicture = function () { const v = inPip; inPip = null; v?.dispatchEvent(new Event('leavepictureinpicture')); return Promise.resolve(); };
  })();`,
  none: `(() => {
    Object.defineProperty(Document.prototype, 'pictureInPictureEnabled', { configurable: true, get: () => false });
  })();`,
};
// Apple's fullscreen player (an iPhone's): its presentation mode, and webkitDisplayingFullscreen, which can stay true
// a while after the mode is back to inline (r2 review: the words twice until playback resumed, paused meanwhile).
// `flagonly`: an older WebKit with the flag and the begin/end events but no presentation mode.
PIP.fullscreen = `(() => {
  let mode = 'inline', flag = false;
  Object.defineProperty(HTMLVideoElement.prototype, 'webkitPresentationMode', { configurable: true, get: () => mode });
  Object.defineProperty(HTMLVideoElement.prototype, 'webkitDisplayingFullscreen', { configurable: true, get: () => flag });
  window.__fs = (v, m, f, ev) => { mode = m; flag = f; v.dispatchEvent(new Event(ev)); };
})();`;
PIP.flagonly = `(() => {
  let flag = false;
  Object.defineProperty(HTMLVideoElement.prototype, 'webkitDisplayingFullscreen', { configurable: true, get: () => flag });
  window.__fs = (v, m, f, ev) => { flag = f; v.dispatchEvent(new Event(ev)); };
})();`;
PIP.notracks = PIP.webkit + `HTMLMediaElement.prototype.addTextTrack = function () { throw new Error('NotSupportedError'); };`;

async function phone(api) {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO,
    '/api/playback/42': { position: 0, duration: 0, tracks: { subtitle: { id: 's0', language: 'en', shift: 1 } } },
    '/api/media/42/subtitles': [{ id: 's0', label: 'English', language: 'en' }],
    '/api/media/42/subtitles/s0.vtt': text(VTT, 'text/vtt') } });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: FILE + PIP[api] });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata' });
    // The kept track (English, 1 s earlier) is on and its words are in the page: both lines at 0:00.
    await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent === 'Line ALine B & co', { what: 'the words in the page' });
    return b;
  } catch (e) {
    await b.close(); // a browser left open keeps node --test waiting
    throw e;
  }
}
// What the element's text tracks hold: the ones the browser would draw (showing), with their cues on its clock.
const tracks = () => [...document.querySelector('#player-dialog video').textTracks].map((t) => ({ kind: t.kind, mode: t.mode,
  cues: [...(t.cues || [])].map((c) => `${c.startTime}-${c.endTime} ${c.text}`) }));
const showing = () => [...document.querySelector('#player-dialog video').textTracks].filter((t) => t.mode === 'showing')
  .flatMap((t) => [...(t.cues || [])].map((c) => `${c.startTime}-${c.endTime} ${c.text}`));
const pressPip = () => document.querySelector('#player-dialog [aria-label="Mini player"]').click();

for (const api of ['webkit', 'standard']) {
  test(`${api} PiP: the chosen words, with their nudge, reach the element's text track in PiP and leave it after`, { skip }, async () => {
    const b = await phone(api);
    try {
      assert.deepEqual(await b.evaluate(showing), [], 'outside PiP the page draws the words; the element shows none (no doubles)');
      await b.evaluate(pressPip);
      const inPip = await b.waitFor((f) => { const got = eval(f)(); return got.length ? got : null; },
        { what: 'words on a showing text track in PiP', timeout: 3000 }, `${showing}`).catch(() => []);
      assert.deepEqual(inPip.sort(), ['0-1 Line A', '0-2 Line B &amp; co'], 'in PiP the same words, 1 s earlier, on the element\'s clock');
      // Leaving PiP: the page draws them again, the element's track is empty and not showing.
      await b.evaluate(() => (document.querySelector('#player-dialog video').webkitPresentationMode !== undefined
        ? document.querySelector('#player-dialog video').webkitSetPresentationMode('inline') : document.exitPictureInPicture()));
      await b.waitFor((f) => eval(f)().length === 0, { what: 'no showing words after PiP', timeout: 3000 }, `${showing}`);
      assert.ok((await b.evaluate(tracks)).every((t) => t.mode !== 'showing' && !t.cues.length));
      assert.equal(await b.evaluate(() => document.querySelector('#player-dialog .player-subs').textContent), 'Line ALine B & co');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

test('no PiP API (an iPhone without the WebKit path): no Mini player, the page draws the words, no text track added', { skip }, async () => {
  const b = await phone('none');
  try {
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog [aria-label="Mini player"]').hidden), true);
    assert.deepEqual(await b.evaluate(tracks), []);
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog .player-subs').textContent), 'Line ALine B & co');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('WebKit PiP where the element refuses a text track: PiP still enters, the page keeps its words, no error', { skip }, async () => {
  const b = await phone('notracks');
  try {
    await b.evaluate(pressPip);
    await b.waitFor(() => document.querySelector('#player-dialog video').webkitPresentationMode === 'picture-in-picture', { what: 'PiP' });
    await b.evaluate(() => document.querySelector('#player-dialog video').dispatchEvent(new Event('timeupdate')));
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog .player-subs').textContent), 'Line ALine B & co');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

for (const api of ['fullscreen', 'flagonly']) {
  test(`Apple fullscreen (${api}): the words go to the native player, and leaving it while paused takes them off at once`, { skip }, async () => {
    const b = await phone(api);
    const fs = (m, f, ev) => b.evaluate(`window.__fs(document.querySelector('#player-dialog video'), ${JSON.stringify(m)}, ${f}, '${ev}')`);
    try {
      await fs('fullscreen', true, api === 'fullscreen' ? 'webkitpresentationmodechanged' : 'webkitbeginfullscreen');
      assert.deepEqual((await b.evaluate(showing)).sort(), ['0-1 Line A', '0-2 Line B &amp; co'], 'Apple\'s player shows the same words');
      assert.equal(await b.evaluate(() => document.querySelector('#player-dialog video').paused), true, 'paused: no timeupdate to fix it');
      // Fails before (fullscreen): the mode is back to inline but the flag still says fullscreen; the track stayed showing
      // under the page's words. (flagonly): webkitbeginfullscreen wasn't listened to, so nothing showed in fullscreen.
      if (api === 'fullscreen') await fs('inline', true, 'webkitpresentationmodechanged');
      else await fs(undefined, false, 'webkitendfullscreen');
      assert.deepEqual(await b.evaluate(showing), [], 'back in the page: the element shows no words (no doubles)');
      await fs(api === 'fullscreen' ? 'inline' : undefined, false, 'webkitendfullscreen');
      assert.deepEqual(await b.evaluate(showing), []);
      assert.equal(await b.evaluate(() => document.querySelector('#player-dialog .player-subs').textContent), 'Line ALine B & co');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

// Build 14 (docs/IOS-PLAYBACK.md "Build 14"): on the test iPhone a track already showing in Apple's full screen drew
// nothing once the film went on into the PiP window; a fresh track did. Full screen → PiP → full screen → inline, 5
// times: the PiP window's words are on a track that was never showing in full screen, the other track is empty and
// off, nothing shows inline, and the element never holds more than 2 tracks. Fails before: one track for both places.
test('full screen → PiP → back, 5 times: PiP gets its own track, the other is empty and off, 2 tracks at most', { skip }, async () => {
  const b = await phone('fullscreen');
  const fs = (m, f) => b.evaluate(`window.__fs(document.querySelector('#player-dialog video'), ${JSON.stringify(m)}, ${f}, 'webkitpresentationmodechanged')`);
  const words = ['0-1 Line A', '0-2 Line B &amp; co'];
  try {
    for (let round = 1; round <= 5; round++) {
      await fs('fullscreen', true);
      const full = await b.evaluate(tracks);
      assert.deepEqual((await b.evaluate(showing)).sort(), words, `round ${round}: full screen shows the words`);
      const fullAt = full.findIndex((t) => t.mode === 'showing');
      await fs('picture-in-picture', false);
      const pip = await b.evaluate(tracks);
      assert.deepEqual((await b.evaluate(showing)).sort(), words, `round ${round}: the PiP window shows the words`);
      const pipAt = pip.findIndex((t) => t.mode === 'showing');
      assert.notEqual(pipAt, fullAt, `round ${round}: not the track that was showing in full screen`);
      assert.ok(pip.every((t, i) => i === pipAt || (t.mode === 'disabled' && !t.cues.length)), `round ${round}: the other track is empty and off`);
      await fs('fullscreen', true);
      assert.deepEqual((await b.evaluate(showing)).sort(), words, `round ${round}: back in full screen, the words once`);
      await fs('inline', false);
      assert.deepEqual(await b.evaluate(showing), [], `round ${round}: inline, the page draws the words, the element none`);
      assert.ok((await b.evaluate(tracks)).every((t) => t.mode !== 'showing' && !t.cues.length));
      assert.ok((await b.evaluate(tracks)).length <= 2, `round ${round}: no pile of tracks`);
    }
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog .player-subs').textContent), 'Line ALine B & co');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// r2 review, test gap: a session that starts at 0:40 (a remux; the load's p.offset 40) and a playing clock. A real
// fMP4 HLS film (ffmpeg, as tests/d33_reload_browser.cjs) played by hls.js: the words on the element's track sit at
// movie time − 40 − the nudge, and as the film plays the track's live cue and the page's words are the same line.
const haveFfmpeg = spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status === 0;
test('PiP in a session from 0:40 (p.offset 40), playing: the element\'s words follow the film\'s time', { skip: skip || (!haveFfmpeg && 'no ffmpeg'), timeout: 120000 }, async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d37-pip-'));
  const ff = (args) => execFileSync('ffmpeg', ['-v', 'error', '-y', ...args], { stdio: 'pipe' });
  const film = path.join(dir, 'film.mp4'), out = path.join(dir, 's40');
  ff(['-f', 'lavfi', '-i', 'testsrc=size=160x90:rate=15:duration=60', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=60',
    '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-g', '15', '-keyint_min', '15', '-sc_threshold', '0', '-b:v', '60k',
    '-c:a', 'aac', '-b:a', '24k', '-shortest', film]);
  fs.mkdirSync(out);
  ff(['-ss', '40', '-i', film, '-c', 'copy', '-f', 'hls', '-hls_time', '4', '-hls_playlist_type', 'vod', '-hls_segment_type', 'fmp4',
    '-hls_fmp4_init_filename', 'init.mp4', '-hls_segment_filename', path.join(out, 'seg%d.m4s'), path.join(out, 'index.m3u8')]);
  const raw = (file, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw: fs.readFileSync(file), type });
  const answers = new Proxy({
    '/api/media/1': { ...MEDIA, id: 1 }, '/api/media/1/playback-info': { ...INFO, mode: 'remux', duration: 60 },
    '/api/playback/1': (req) => (req.method === 'PUT' ? reply(204) : { position: 40, duration: 60, updated_at: 1, server_time: Date.now() / 1000,
      tracks: { subtitle: { id: 's0', language: 'en', shift: 1 } } }),
    '/api/media/1/hls': () => ({ session: 's40', playlist: '/api/media/hls/s40/index.m3u8', start: 40, timeline: 'vod' }),
    '/api/media/1/subtitles': [{ id: 's0', label: 'English', language: 'en' }],
    // C from 0:40 to 0:43, D from 0:45 to 0:48; 1 s earlier (the nudge) and on the session's clock (− 40): C 0–2, D 4–7
    '/api/media/1/subtitles/s0.vtt': text('WEBVTT\n\n00:00:40.000 --> 00:00:43.000\nLine C\n\n00:00:45.000 --> 00:00:48.000\nLine D\n', 'text/vtt'),
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      const m = /^\/api\/media\/hls\/s40(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[1]) return reply(204);
      if (m[1] === 'stats') return {};
      const file = path.join(out, m[1]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return raw(file, m[1].endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : m[1].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  const b = await launch({ answers, timeout: 30000 });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: PIP.standard });
    await b.open('#/watch/1');
    await b.waitFor(() => document.querySelector('#player-dialog video')?.readyState >= 1, { what: 'the film', timeout: 30000 });
    await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent === 'Line C', { what: 'C in the page at 0:40' });
    await b.evaluate(pressPip);
    await b.waitFor((f) => eval(f)().length === 2, { what: 'the words in PiP', timeout: 3000 }, `${showing}`);
    assert.deepEqual((await b.evaluate(showing)).sort(), ['0-2 Line C', '4-7 Line D'], 'movie time − 40 − 1 on the element\'s clock');
    await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true, awaitPromise: true });
    const live = await b.waitFor(() => {
      const v = document.querySelector('#player-dialog video');
      if (!(v.currentTime > 4.3 && v.currentTime < 6.5)) return null;
      const t = [...v.textTracks].find((x) => x.mode === 'showing');
      return { at: v.currentTime, cue: [...(t?.activeCues || [])].map((c) => c.text).join('|'), page: document.querySelector('#player-dialog .player-subs').textContent };
    }, { what: 'the film at 0:44.3–0:46.5', timeout: 30000 });
    assert.equal(live.cue, 'Line D', `the element's live words at ${live.at.toFixed(2)} s on its clock`);
    assert.equal(live.page, 'Line D', 'the page says the same line at the same time');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
