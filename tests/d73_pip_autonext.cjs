// #73 (docs/STREAMING.md "#73: the next episode in the PiP window"). The player made a new <video> for each episode
// and emptied the old one, which an iPhone leaves in its PiP window, frozen; the new element was never in PiP, so its
// words were never put on its text track. The whole real web app in headless Chrome (tests/sheet_browser.js) at phone
// size, with PiP per element through WebKit's presentation mode (an iPhone) and through the standard API: E1 in PiP
// with its words, its end starts E2 by itself (auto-next), and E2 must play in the same element, still in PiP, with
// its own words and none of E1's; back from PiP, the words are the page's again. Outside PiP, auto-next still makes a
// new element; the kept element reuses its text tracks (#1051 r1 desk 5). On the base (344b1a51) both PiP cases fail: the PiP element is E1's, off the page, still showing "End
// of one". Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d73_pip_autonext.cjs. Skipped without Chrome or Chromium.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
// The 180 s WebM of tests/d32_player_ui_browser.cjs (keyframes every 9 s), so E1 can be near its end.
// pragma: allowlist nextline secret
const EPISODE = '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';
const FILE = `(() => {
  const url = 'data:video/webm;base64,${EPISODE}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
})();`;
// PiP as each browser has it, per element: WebKit's presentation mode (an iPhone) keeps its window with the element that
// entered it until that element leaves it, whatever the page does to the element (emptied, removed); the standard API
// (Chrome) names one pictureInPictureElement.
const PIP = {
  webkit: `(() => {
    HTMLVideoElement.prototype.webkitSupportsPresentationMode = function (m) { return m === 'picture-in-picture' && !!this.currentSrc; };
    Object.defineProperty(HTMLVideoElement.prototype, 'webkitPresentationMode', { configurable: true, get() { return this.__mode || 'inline'; } });
    HTMLVideoElement.prototype.webkitSetPresentationMode = function (m) { this.__mode = m; this.dispatchEvent(new Event('webkitpresentationmodechanged')); };
    window.__inPip = (v) => v.webkitPresentationMode === 'picture-in-picture';
    window.__leave = (v) => v.webkitSetPresentationMode('inline');
  })();`,
  standard: `(() => {
    let inPip = null;
    Object.defineProperty(Document.prototype, 'pictureInPictureEnabled', { configurable: true, get: () => true });
    Object.defineProperty(Document.prototype, 'pictureInPictureElement', { configurable: true, get: () => inPip });
    HTMLVideoElement.prototype.requestPictureInPicture = function () { inPip = this; this.dispatchEvent(new Event('enterpictureinpicture')); return Promise.resolve({}); };
    Document.prototype.exitPictureInPicture = function () { const v = inPip; inPip = null; v?.dispatchEvent(new Event('leavepictureinpicture')); return Promise.resolve(); };
    window.__inPip = (v) => inPip === v;
    window.__leave = () => document.exitPictureInPicture();
  })();`,
};
const MEDIA = { id: 42, title: 'Fixture.S01E01.mkv', rel_path: 'Shows/Fixture/Fixture.S01E01.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 180, video: { codec: 'h264' }, convertible: true, language: 'en',
  audio: [{ codec: 'aac', channels: 2, language: 'en' }] };
const subs = [{ id: 's0', label: 'English', language: 'en' }];
const answers = {
  '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO,
  '/api/media/42/display': { title: 'Fixture', kind: 'series', season: 1, episode: 1, subtitle: 'S1 E1',
    next: { media_id: 43, season: 1, episode: 2, title: 'Fixture', episode_title: 'Next' } },
  '/api/playback/42': { position: 170, duration: 180, tracks: { subtitle: { id: 's0', language: 'en', shift: 0 } } },
  '/api/media/42/subtitles': subs,
  '/api/media/42/subtitles/s0.vtt': text('WEBVTT\n\n00:02:50.000 --> 00:02:59.000\nEnd of one\n', 'text/vtt'),
  '/api/library': { items: [] },
  '/api/media/43': { ...MEDIA, id: 43, title: 'Fixture.S01E02.mkv', rel_path: 'Shows/Fixture/Fixture.S01E02.mkv' },
  '/api/media/43/playback-info': INFO,
  '/api/media/43/display': { title: 'Fixture', kind: 'series', season: 1, episode: 2, subtitle: 'S1 E2' },
  '/api/playback/43': { position: 0, duration: 180, tracks: { subtitle: { id: 's0', language: 'en', shift: 0 } } },
  '/api/media/43/subtitles': subs,
  '/api/media/43/subtitles/s0.vtt': text('WEBVTT\n\n00:00:00.000 --> 00:00:05.000\nStart of two\n', 'text/vtt'),
};
// The element in the PiP window (any on the page or off it, marked by the test) and the words it shows there.
const pip = () => {
  const v = window.__videos.find((x) => window.__inPip(x));
  return v && { mark: v.__mark, connected: v.isConnected, inDialog: v === document.querySelector('#player-dialog video'),
    videos: document.querySelectorAll('#player-dialog video').length,
    showing: [...v.textTracks].filter((t) => t.mode === 'showing').flatMap((t) => [...(t.cues || [])].map((c) => c.text)),
    others: [...v.textTracks].filter((t) => t.mode !== 'showing').flatMap((t) => [...(t.cues || [])].map((c) => c.text)) };
};
// Every <video> the page makes, so one emptied and dropped from the page can still be asked whether it is in PiP.
const TRACK = `(() => {
  window.__videos = [];
  const make = Document.prototype.createElement;
  Document.prototype.createElement = function (tag, o) { const el = make.call(this, tag, o); if (String(tag).toLowerCase() === 'video') window.__videos.push(el); return el; };
})();`;

async function phone(api, more = {}) {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: { ...answers, ...more } });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: FILE + PIP[api] + TRACK });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('#player-dialog .player-stage video')?.readyState >= 1, { what: 'E1 metadata' });
    await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent === 'End of one', { what: 'E1 words in the page' });
    await b.waitFor(() => !document.querySelector('#player-dialog .upnext-go')?.hidden, { what: 'E2 as the next episode' });
    await b.evaluate(() => { document.querySelector('#player-dialog video').__mark = 'E1'; });
    return b;
  } catch (e) {
    await b.close(); // a browser left open keeps node --test waiting
    throw e;
  }
}
// E1 ends by itself (the player's own end: 178 s of 180), and auto-next starts E2.
async function autoNext(b) {
  await b.evaluate(() => {
    const v = document.querySelector('#player-dialog video');
    v.currentTime = 178;
    return new Promise((done) => v.addEventListener('seeked', done, { once: true }));
  });
  await b.evaluate(() => document.querySelector('#player-dialog video').dispatchEvent(new Event('ended')));
  await b.waitFor(() => document.querySelector('#player-sub')?.textContent.includes('E2')
    && document.querySelector('#player-dialog video')?.readyState >= 1, { what: 'E2 playing', timeout: 10000 });
}

for (const api of ['webkit', 'standard']) {
  test(`${api} PiP, auto-next: the next episode plays on in the PiP window with its own words`, { skip, timeout: 60000 }, async () => {
    const b = await phone(api);
    try {
      await b.evaluate(() => document.querySelector('#player-dialog [aria-label="Mini player"]').click());
      const before = await b.waitFor((f) => { const got = eval(f)(); return got?.showing.length ? got : null; },
        { what: 'E1 words in PiP', timeout: 3000 }, `${pip}`);
      assert.deepEqual(before.showing, ['End of one']);
      const tracks = () => document.querySelector('#player-dialog video').textTracks.length;
      const e1Tracks = await b.evaluate(tracks);
      await autoNext(b);
      // Fails before: the PiP window kept E1's emptied element (dropped from the page) with E1's last words, and E2's
      // new element was never in PiP.
      const after = await b.waitFor((f) => { const got = eval(f)(); return got?.showing.length && got.inDialog ? got : null; },
        { what: 'E2 words in PiP', timeout: 5000 }, `${pip}`).catch(async () => b.evaluate(`(${pip})()`));
      assert.deepEqual(after && { ...after, others: undefined }, { mark: 'E1', connected: true, inDialog: true, videos: 1,
        showing: ['Start of two'], others: undefined }, 'the PiP window plays E2, in the one element, with E2\'s words');
      assert.ok(!after.others.includes('End of one'), 'none of E1\'s words are left on the element');
      // #1051 r1 (desk, 5): the kept element reuses its track pair; before, each episode added its own (a text track
      // can't be removed, so they piled up across a binge).
      assert.equal(await b.evaluate(tracks), e1Tracks, 'E2 adds no text track to the kept element');
      assert.equal(await b.evaluate(() => document.querySelector('#player-dialog video').classList.contains('is-kept')), false);
      // Back from PiP: E2's words are the page's again, and the element shows none (no doubles).
      await b.evaluate(() => window.__leave(document.querySelector('#player-dialog video')));
      await b.waitFor((f) => { const got = eval(f)(); return !got; }, { what: 'out of PiP', timeout: 3000 }, `${pip}`);
      await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent === 'Start of two', { what: 'E2 words in the page' });
      assert.deepEqual(await b.evaluate(() => [...document.querySelector('#player-dialog video').textTracks]
        .filter((t) => t.mode === 'showing').length), 0);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

// Desk r1: the viewer closes the player while E2 is still on its way (its answer held back, as a Get & play preparing
// keeps it) and E1's element waits in the PiP window for it. The close must end that window and drop the element: on
// 2657181b it stayed in PiP, kept, and the next Play reused it, so an unrelated film started in the old window.
for (const api of ['webkit', 'standard']) {
  test(`${api} PiP, closed while the next episode is on its way: the window ends, the next Play starts clean`, { skip, timeout: 60000 }, async () => {
    let release;
    const held = new Promise((done) => { release = done; });
    const b = await phone(api, { '/api/media/43/playback-info': async () => { await held; return INFO; } });
    try {
      await b.evaluate(() => document.querySelector('#player-dialog [aria-label="Mini player"]').click());
      await b.waitFor((f) => !!eval(f)()?.showing.length, { what: 'E1 words in PiP', timeout: 3000 }, `${pip}`);
      await b.evaluate(() => {
        const v = document.querySelector('#player-dialog video');
        v.currentTime = 178;
        return new Promise((done) => v.addEventListener('seeked', done, { once: true }));
      });
      await b.evaluate(() => document.querySelector('#player-dialog video').dispatchEvent(new Event('ended')));
      await b.waitFor(() => { const v = window.__videos.find((x) => x.__mark === 'E1'); return !!v?.classList.contains('is-kept') && window.__inPip(v); },
        { what: 'E1 kept in PiP for E2', timeout: 10000 });
      await b.evaluate(() => document.querySelector('#player-dialog').close());
      release();
      // A dialog's close event is queued (a task after close()), so wait for its handler before reading.
      const leftNow = () => { const v = window.__videos.find((x) => x.__mark === 'E1');
        return { inPip: window.__videos.some((x) => window.__inPip(x)), connected: v.isConnected, playing: !v.paused }; };
      const left = await b.waitFor((f) => { const got = eval(f)(); return !got.inPip && !got.connected ? got : null; },
        { what: 'the close handled', timeout: 3000 }, `${leftNow}`).catch(async () => b.evaluate(`(${leftNow})()`));
      assert.deepEqual(left, { inPip: false, connected: false, playing: false }, 'the close ended the PiP window and let E1\'s element go');
      // The next Play: a new element, on the page, not in PiP (before, the kept one came back, still in the old window).
      await b.evaluate(() => { location.hash = '#/home'; });
      await b.evaluate(() => { location.hash = '#/watch/42'; });
      await b.waitFor(() => document.querySelector('#player-dialog')?.open && document.querySelector('#player-dialog .player-stage video')?.readyState >= 1,
        { what: 'the next Play', timeout: 10000 });
      assert.deepEqual(await b.evaluate(() => { const v = document.querySelector('#player-dialog video');
        return { mark: v.__mark ?? null, kept: v.classList.contains('is-kept'), inPip: window.__videos.some((x) => window.__inPip(x)) }; }),
      { mark: null, kept: false, inPip: false });
      assert.deepEqual(await b.errors(), []);
    } finally {
      release();
      await b.close();
    }
  });
}

test('auto-next outside PiP: the next episode gets a new element, as before', { skip, timeout: 60000 }, async () => {
  const b = await phone('webkit');
  try {
    await autoNext(b);
    await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent === 'Start of two', { what: 'E2 words in the page' });
    assert.deepEqual(await b.evaluate(() => ({ mark: document.querySelector('#player-dialog video').__mark ?? null,
      videos: document.querySelectorAll('#player-dialog video').length, kept: !!document.querySelector('video.is-kept') })),
    { mark: null, videos: 1, kept: false });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
