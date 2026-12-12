// Day 29 owner P0 (docs/IOS-PLAYBACK.md "Day 29: PiP back on the bar"; owner: "the second time this ui regression
// has happened where the pip button ... stops working ... especially on mobile"). The whole real web app in headless
// Chrome (tests/sheet_browser.js) at phone sizes with touch, the owner's iPhone case: Quality, two soundtracks and an
// AirPlay receiver. On 11-29 PiP moved into Options, whose scroll box is 50vh: on a phone held sideways PiP sat below
// it and a tap there met the seek bar. The ratchet: PiP is one real tap from the shown controls, in both APIs (WebKit's
// presentation modes, the standard one), portrait and landscape, and that tap asks for PiP inside the gesture.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_pip.cjs. Skipped without Chrome or Chromium.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 5844, video: { codec: 'h264' }, convertible: true,
  audio: [{ codec: 'aac', channels: 2 }, { codec: 'aac', channels: 6, language: 'fr' }] };
// The file is a 2 s black 32×18 WebM (ffmpeg -f lavfi -i color=black:size=32x18:rate=5 -t 2 -c:v libvpx -an): the
// harness answers JSON only, and the element needs real metadata.
// pragma: allowlist nextline secret
const WEBM = 'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAKIEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHGTbuMU6uEElTDZ1OsggEQTbuMU6uEHFO7a1OsggJy7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmoCrXsYMPQkBNgIRMYXZmV0GETGF2ZkSJiECfQAAAAAAAFlSua8WuAQAAAAAAADzXgQFzxYgAAAAAAAAAAZyBACK1nIN1bmSGhVZfVlA4g4EBI+ODhAvrwgDgAQAAAAAAAAmwgSC6gRKagQISVMNn33NzAQAAAAAAAFVjwItjxYgAAAAAAAAAAWfIAQAAAAAAABhFo4dFTkNPREVSRIeLTGF2YyBsaWJ2cHhnyKJFo4hEVVJBVElPTkSHlDAwOjAwOjAyLjAwMDAwMDAwMAAAH0O2dUD454EAo6SBAACAMAIAnQEqIAASAABHCIWFiIWEiAICAAeQ88nA/v+rUICjlYEAyACxAQABEBAAGAAYWC/0AAhwAKOVgQGQALEBAAEQEAAYABhYL/QACHAAo5WBAlgAsQEAARAQABgAGFgv9AAIcACjlYEDIACxAQABEBAAGAAYWC/0AAhwAKOVgQPoALEBAAEQEAAYABhYL/QACHAAo5WBBLAAsQEAARAQABgAGFgv9AAIcACjlYEFeACxAQABEBAUYABhYL/QACHAAKOVgQZAALEBAAEQEAAYABhYL/QACHAAo5WBBwgAsQEAARAQABgAGFgv9AAIcAAcU7trkbuPs4EAt4r3gQHxggF08IED';
const FILE = `(() => {
  const url = 'data:video/webm;base64,${WEBM}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
})();`;
// What PiP was asked, and whether the ask came inside a gesture. WebKit: the prefixed probe says yes once there is a
// player (a source), as on an iPhone; Chrome: the standard API. AirPlay is offered (a receiver nearby).
const PIP = {
  webkit: `(() => { window.__pip = [];
    HTMLVideoElement.prototype.webkitSupportsPresentationMode = function (m) { return m === 'picture-in-picture' && !!this.currentSrc; };
    HTMLVideoElement.prototype.webkitSetPresentationMode = function (m) { window.__pip.push({ mode: m, gesture: navigator.userActivation.isActive }); };
    HTMLVideoElement.prototype.webkitShowPlaybackTargetPicker = function () {};
  })();`,
  standard: `(() => { window.__pip = [];
    Object.defineProperty(Document.prototype, 'pictureInPictureEnabled', { configurable: true, get: () => true });
    HTMLVideoElement.prototype.requestPictureInPicture = function () { window.__pip.push({ mode: 'standard', gesture: navigator.userActivation.isActive }); return new Promise(() => {}); };
  })();`,
};

async function phone(api, viewport, info = INFO) {
  const b = await launch({ viewport, mobile: true, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': info, '/api/playback/42': { position: 0, duration: 0 } } });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: FILE + PIP[api] });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata' });
    await b.evaluate(() => document.querySelector('.player-stage video').dispatchEvent(
      Object.assign(new Event('webkitplaybacktargetavailabilitychanged'), { availability: 'available' })));
    return b;
  } catch (e) {
    await b.close(); // a browser left open keeps node --test waiting
    throw e;
  }
}
// A real finger: touchstart and touchend at the point (Chrome makes the pointer events and the click).
async function tap(b, { x, y }) {
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  await wait(50);
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await wait(300);
}
// The PiP control the viewer can see with the controls shown: on screen, not inside a closed menu, and what a finger
// at its centre meets (nothing covers it, no scroll box clips it).
const reachable = () => {
  const pip = [...document.querySelectorAll('.player-controls [aria-label="Mini player"]')]
    .find((x) => x.getBoundingClientRect().width && !x.closest('[hidden]'));
  if (!pip) return null;
  const r = pip.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
  return { x, y, met: pip.contains(document.elementFromPoint(x, y)), inMenu: !!pip.closest('.player-menu') };
};

for (const [name, viewport] of [['landscape', { width: 844, height: 390 }], ['portrait', { width: 390, height: 844 }]]) {
  for (const api of ['webkit', 'standard']) {
    test(`a phone (${name}, ${api} PiP): PiP is one tap on the shown controls, and the tap asks for it in the gesture`, { skip }, async () => {
      const b = await phone(api, viewport);
      try {
        const at = await b.waitFor(reachable, { what: 'a PiP control on the shown controls', timeout: 3000 }).catch(() => null);
        assert.ok(at, 'no PiP control on the controls (behind Options?)');
        assert.equal(at.inMenu, false, 'PiP sits inside a menu');
        assert.equal(at.met, true, 'a finger at PiP meets something else');
        await tap(b, at);
        const asked = await b.evaluate(() => window.__pip);
        assert.deepEqual(asked, [{ mode: api === 'webkit' ? 'picture-in-picture' : 'standard', gesture: true }]);
        assert.deepEqual(await b.errors(), []);
      } finally {
        await b.close();
      }
    });
  }
}

// Feature (owner: "5-6x click options menu on mobile brings up the native video debug menu", meaning Clearstream's
// player diagnostics): five quick taps on Options open the playback stats with what a stall needs; four don't; its
// close closes it. Only this viewing's own title and copy (a copy still downloading, held by the opening engine).
test('a phone: five quick taps on Options open the player diagnostics; four do not; Close closes them', { skip }, async () => {
  const info = { ...INFO, downloading: { fraction: 0.43, playable_seconds: 2500, holder: 'engine' } };
  const b = await phone('webkit', { width: 390, height: 844 }, info);
  const stats = () => b.evaluate(() => {
    const panel = document.querySelector('.player-stats');
    return panel.hidden ? null : Object.fromEntries([...panel.querySelectorAll('dt')].map((dt) => [dt.textContent, dt.nextElementSibling.textContent]));
  });
  const taps = async (n) => {
    const at = await b.evaluate(() => { const r = document.querySelector('.player-options > :last-child').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
    for (let i = 0; i < n; i++) {
      await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [at] });
      await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      await wait(120);
    }
  };
  try {
    await taps(4);
    await wait(800);
    assert.equal(await stats(), null, 'four taps: no panel');
    await taps(5);
    const shown = await b.waitFor(() => !document.querySelector('.player-stats').hidden, { what: 'the panel', timeout: 2000 }).then(stats);
    assert.equal(shown.PiP, 'Offered');
    assert.equal(shown.Copy, '43% · engine');
    assert.match(shown.Playback, /^Direct play, via the file/);
    assert.equal(shown.Version, '15', 'the app.js version the page loaded');
    for (const row of ['Buffer', 'Bitrate', 'State', 'Title']) assert.ok(row in shown, row);
    assert.match(shown.Title, /\(#42\)$/, 'this viewing\'s title only');
    assert.equal(await b.evaluate(() => document.querySelector('.player-advanced').hidden), true, 'Options closed under it');
    await b.click('.player-stats [aria-label="Close playback stats"]');
    assert.equal(await stats(), null, 'closed');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
