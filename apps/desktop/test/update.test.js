'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const update = require('../src/lib/update');

const ORIGIN = 'https://nas.example.ts.net';
const manifest = (body, platform = 'win32') => update.parseManifest(body, { platform, origin: ORIGIN });
const NEWER = manifest({ version: '0.3.0', notes: 'Faster starts.', downloads: { win32: `${ORIGIN}/static/apps/Clearstream-Setup-0.3.0.exe` } });

test('versions compare as numbers, and anything else is not a version', () => {
  assert.equal(update.compare('0.10.0', '0.9.9'), 1);
  assert.equal(update.compare('1.0.0', '1.0.0'), 0);
  assert.equal(update.compare('0.2.0', '0.2.1'), -1);
  assert.equal(update.compare('0.3.0-beta', '0.2.0'), null);
  assert.equal(update.compare(undefined, '0.2.0'), null);
});

test('only the server\'s own address is ever opened', () => {
  assert.equal(update.downloadUrl('/apps/Clearstream-Setup-0.3.0.exe', ORIGIN), `${ORIGIN}/apps/Clearstream-Setup-0.3.0.exe`);
  assert.equal(update.downloadUrl('http://192.168.1.4:8000/x.exe', 'http://192.168.1.4:8000'), 'http://192.168.1.4:8000/x.exe');
  assert.equal(update.downloadUrl('http://evil.example/x.exe', ORIGIN), null);
  assert.equal(update.downloadUrl('javascript:alert(1)', ORIGIN), null);
  assert.equal(update.downloadUrl('file:///C:/x.exe', ORIGIN), null);
  assert.equal(update.downloadUrl('', ORIGIN), null);
});

test('day-21 review: a download is opened only from the server\'s own address, never another https site', () => {
  // A desktop on the NAS's plain-http home address reads the manifest in clear: whoever changes it on its way could
  // point Download at their own https site. Before, any https link was opened.
  const LAN = 'http://192.168.1.4:8000';
  assert.equal(update.downloadUrl('https://evil.example/Clearstream-Setup-0.3.0.exe', LAN), null);
  assert.equal(update.downloadUrl('https://evil.example/Clearstream-Setup-0.3.0.exe', ORIGIN), null);
  assert.equal(update.downloadUrl('https://nas.example.ts.net.evil.example/x.exe', ORIGIN), null);
  assert.equal(update.downloadUrl('https://nas.example.ts.net:8443/x.exe', ORIGIN), null); // another port, another server
  assert.equal(update.downloadUrl('https://192.168.1.4:8000/x.exe', LAN), null); // another scheme is another origin
  assert.equal(update.downloadUrl('//evil.example/x.exe', ORIGIN), null);
  assert.equal(update.downloadUrl('/static/apps/x.exe', LAN), `${LAN}/static/apps/x.exe`);
  assert.equal(update.downloadUrl('https://NAS.example.ts.net:443/x.exe', ORIGIN), `${ORIGIN}/x.exe`);
  assert.equal(manifest({ version: '0.3.0', downloads: { win32: 'https://files.example/x.exe' } }).url, null);
});

test('a manifest gives this platform\'s download, or none', () => {
  assert.deepEqual(NEWER, { version: '0.3.0', notes: 'Faster starts.', url: `${ORIGIN}/static/apps/Clearstream-Setup-0.3.0.exe` });
  assert.equal(manifest({ version: '0.3.0', downloads: { win32: `${ORIGIN}/y.exe` } }, 'linux').url, null);
  assert.equal(manifest({ version: 'latest' }), null);
  assert.equal(manifest(null), null);
  assert.equal(manifest({ version: '0.3.0', notes: 'x'.repeat(900) }).notes.length, 300);
});

test('the automatic check offers a newer version once, and never over a film', () => {
  const base = { current: '0.2.0', manifest: NEWER };
  assert.equal(update.decide(base), 'offer');
  assert.equal(update.decide({ ...base, playing: true }), 'wait');
  assert.equal(update.decide({ ...base, dismissed: '0.3.0' }), 'quiet');
  assert.equal(update.decide({ ...base, dismissed: '0.2.5' }), 'offer'); // a newer one than the declined one
  assert.equal(update.decide({ ...base, current: '0.3.0' }), 'quiet');
  assert.equal(update.decide({ ...base, current: '0.4.0' }), 'quiet');
  assert.equal(update.decide({ current: '0.2.0', manifest: { ...NEWER, url: null } }), 'quiet');
  assert.equal(update.decide({ current: '0.2.0', manifest: null }), 'quiet');
});

test('Check for Updates always answers, in true words', () => {
  const base = { current: '0.2.0', manual: true };
  assert.equal(update.decide({ ...base, manifest: NEWER, dismissed: '0.3.0' }), 'offer');
  assert.equal(update.decide({ ...base, manifest: NEWER, playing: true }), 'offer');
  assert.equal(update.decide({ ...base, manifest: { ...NEWER, version: '0.2.0' } }), 'current');
  assert.equal(update.decide({ ...base, manifest: { ...NEWER, url: null } }), 'no-download');
  assert.equal(update.decide({ ...base, manifest: null }), 'unknown');
  const offer = update.words('offer', { current: '0.2.0', manifest: NEWER });
  assert.equal(offer.message, 'Clearstream 0.3.0 is available');
  assert.match(offer.detail, /^You have 0\.2\.0\. Faster starts\. Download opens it in your browser/);
  assert.match(update.words('no-download', { current: '0.2.0', manifest: NEWER, platformName: 'Windows' }).detail, /for Windows yet/);
  for (const o of ['current', 'unknown', 'unreachable']) assert.ok(update.words(o, { current: '0.2.0', manifest: NEWER }).message);
});

// An Updater with fakes: the server's answer, the film, the dialogs and the remembered "Not now".
function fakeUpdater({ manifest = NEWER, reached = true, film = false, answer = true } = {}) {
  const log = [];
  let dismissed = null;
  const state = { film, answer };
  const updater = new update.Updater({
    current: '0.2.0',
    platformName: 'Windows',
    fetchManifest: async () => ({ manifest, reached }),
    filmOpen: () => state.film,
    canShow: () => true,
    ask: async (w) => { log.push(['ask', w.message]); await new Promise((r) => setImmediate(r)); return state.answer; },
    tell: async (w) => { log.push(['tell', w.message]); },
    openUrl: (url) => log.push(['open', url]),
    store: { get: () => dismissed, set: (v) => { dismissed = v; log.push(['dismissed', v]); } },
  });
  return { updater, log, state };
}

test('an offer never appears over a film, even a paused one, and appears once it closes', async () => {
  const { updater, log, state } = fakeUpdater({ film: true });
  assert.equal(await updater.check(false), 'wait');
  assert.deepEqual(log, []);
  await updater.filmClosed(); // still open (paused): nothing
  assert.deepEqual(log, []);
  state.film = false;
  await updater.filmClosed();
  assert.deepEqual(log, [['ask', 'Clearstream 0.3.0 is available'], ['open', NEWER.url]]);
  await updater.filmClosed(); // shown once
  assert.equal(log.length, 2);
});

test('Not now is remembered for that version; the menu still answers', async () => {
  const { updater, log } = fakeUpdater({ answer: false });
  assert.equal(await updater.check(false), 'offer');
  assert.deepEqual(log, [['ask', 'Clearstream 0.3.0 is available'], ['dismissed', '0.3.0']]);
  assert.equal(await updater.check(false), 'quiet');
  assert.equal(log.length, 2);
  assert.equal(await updater.check(true), 'offer'); // the person asked
  assert.equal(log.length, 4);
});

test('the menu shows an offer even with a film open; one dialog at a time', async () => {
  const { updater, log } = fakeUpdater({ film: true });
  await Promise.all([updater.check(true), updater.check(true)]);
  assert.deepEqual(log.filter(([k]) => k === 'ask').length, 1);
});

test('a server that does not answer: silent automatically, plain words from the menu', async () => {
  const { updater, log } = fakeUpdater({ reached: false, manifest: null });
  assert.equal(await updater.check(false), 'quiet');
  assert.deepEqual(log, []);
  assert.equal(await updater.check(true), 'unreachable');
  assert.deepEqual(log, [['tell', 'Couldn’t check for updates']]);
});

test('the server\'s manifest is valid and never ahead of this app', () => {
  const file = path.join(__dirname, '..', '..', '..', 'app', 'static', 'apps', 'desktop.json');
  const body = JSON.parse(fs.readFileSync(file, 'utf8'));
  const pkg = require('../package.json');
  assert.equal(update.MANIFEST_PATH, '/static/apps/desktop.json');
  assert.ok(update.parseManifest(body, { platform: 'win32', origin: ORIGIN }));
  // Announcing a version this tree can't build would offer the family something that doesn't exist.
  assert.notEqual(update.compare(body.version, pkg.version), 1);
  for (const [platform, url] of Object.entries(body.downloads || {})) {
    assert.ok(['win32', 'darwin', 'linux'].includes(platform), platform);
    assert.ok(update.downloadUrl(url, ORIGIN), url);
  }
});
