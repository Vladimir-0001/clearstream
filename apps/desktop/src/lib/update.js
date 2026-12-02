'use strict';
// "Is there a newer Clearstream for this computer?" The server publishes the current desktop release in a small
// file it serves with the web app (app/static/apps/desktop.json, at /static/apps/desktop.json):
//   { "version": "0.3.0", "notes": "One sentence.", "downloads": { "win32": "https://…/Clearstream-Setup-0.3.0.exe" } }
// The app only offers the download: the browser fetches it and the person runs it. It never downloads or installs
// anything itself, because the builds are unsigned (no paid certificate): a silent self-update of unsigned code
// would make the server a way to run any program on every family computer. See README.md "Day 21".

const MANIFEST_PATH = '/static/apps/desktop.json';
const VERSION = /^(\d{1,4})\.(\d{1,4})\.(\d{1,6})$/;
const PLATFORMS = new Set(['win32', 'darwin', 'linux']);

// -1, 0 or 1; null when either isn't a plain x.y.z version.
function compare(a, b) {
  const pa = VERSION.exec(String(a ?? '')), pb = VERSION.exec(String(b ?? ''));
  if (!pa || !pb) return null;
  for (let i = 1; i <= 3; i++) {
    const d = Number(pa[i]) - Number(pb[i]);
    if (d) return d > 0 ? 1 : -1;
  }
  return 0;
}

// A download address the app will open: the server's own origin only (a relative path is the server's). Day-21
// review: "https anywhere" let anyone who can change the manifest on its way send the family to their own site; a
// desktop on a NAS's plain-http home address reads the manifest in clear. The server serves its own installers.
// Anything else (javascript:, file:, another site, https or not) is refused.
function downloadUrl(raw, origin) {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  let url, own;
  try { url = new URL(raw.trim(), `${origin}/`); own = new URL(origin).origin; } catch { return null; }
  if ((url.protocol === 'https:' || url.protocol === 'http:') && url.origin === own) return url.href;
  return null;
}

// The manifest for this platform: { version, notes, url } (url null when there is no download for it), or null
// when the file isn't a usable manifest.
function parseManifest(body, { platform, origin }) {
  if (!body || typeof body !== 'object' || compare(body.version, '0.0.0') === null) return null;
  const notes = typeof body.notes === 'string' ? body.notes.trim().slice(0, 300) : '';
  const downloads = body.downloads && typeof body.downloads === 'object' ? body.downloads : {};
  const url = PLATFORMS.has(platform) ? downloadUrl(downloads[platform], origin) : null;
  return { version: body.version, notes, url };
}

// What to do with a check's result.
//   current: this app's version; manifest: parseManifest's result (or null); dismissed: the version the person
//   answered "Not now" to; playing: a film is open in the player (playing or paused); manual: the person asked (menu).
// Returns one of:
//   'offer'   a newer version with a download: ask (Download / Not now)
//   'wait'    (automatic only) a newer version, but a film is open: ask once the player closes (never over a film)
//   'quiet'   nothing to say (automatic check: up to date, no download for this computer, or already declined)
//   'current' (manual only) this is the newest version
//   'no-download' (manual only) newer exists but the server has no download for this computer
//   'unknown' (manual only) the server publishes no usable manifest
function decide({ current, manifest, dismissed = null, playing = false, manual = false }) {
  if (!manifest) return manual ? 'unknown' : 'quiet';
  const newer = compare(manifest.version, current) === 1;
  if (!newer) return manual ? 'current' : 'quiet';
  if (!manifest.url) return manual ? 'no-download' : 'quiet';
  if (!manual && dismissed === manifest.version) return 'quiet';
  if (playing && !manual) return 'wait'; // the person who asked gets the answer now
  return 'offer';
}

// The words for each outcome (a dialog's message and detail). Plain and true: what exists, what pressing does.
function words(outcome, { current, manifest, platformName = 'this computer' }) {
  const v = manifest?.version;
  switch (outcome) {
    case 'offer':
    case 'wait':
      return {
        message: `Clearstream ${v} is available`,
        detail: [`You have ${current}.`, manifest.notes,
          'Download opens it in your browser; run it to update. Your server, sign-in and stored films are kept.']
          .filter(Boolean).join(' '),
      };
    case 'current': return { message: 'Clearstream is up to date', detail: `You have ${current}, the newest version your server knows.` };
    case 'no-download': return { message: `Clearstream ${v} exists`, detail: `Your server doesn’t offer it for ${platformName} yet. You have ${current}.` };
    case 'unknown': return { message: 'Your server doesn’t list desktop updates', detail: `You have ${current}. Ask the person who runs your Clearstream for newer versions.` };
    case 'unreachable': return { message: 'Couldn’t check for updates', detail: 'Your server didn’t answer. Try again when it’s reachable.' };
    default: return null;
  }
}

// The checks and the dialogs, with everything outside injected (main.js gives it Electron's; the tests give fakes):
//   current: this app's version; platformName: "Windows"…
//   fetchManifest(): { manifest, reached } (reached false when the server didn't answer)
//   filmOpen(): a film is open in the player (playing or paused)
//   ask(words): true for Download; tell(words): an OK dialog; openUrl(url); canShow(): a window exists
//   store: { get(), set(version) } for the version answered "Not now"
// One dialog at a time. An offer that comes while a film is open waits for filmClosed(), never shows over it.
class Updater {
  constructor(deps) {
    this.d = deps;
    this.waiting = null;
    this.showing = false;
  }

  async check(manual = false) {
    const { manifest, reached } = await this.d.fetchManifest();
    const outcome = reached
      ? decide({ current: this.d.current, manifest, dismissed: this.d.store.get() ?? null, playing: this.d.filmOpen(), manual })
      : (manual ? 'unreachable' : 'quiet');
    if (outcome === 'wait') this.waiting = manifest;
    else if (outcome === 'offer') await this.offer(manifest, manual);
    else if (outcome !== 'quiet') await this.dialog(() => this.d.tell(words(outcome, { current: this.d.current, manifest, platformName: this.d.platformName })));
    return outcome;
  }

  // The player closed (or nothing is open any more): a waiting offer is shown now.
  async filmClosed() {
    if (this.waiting && !this.d.filmOpen()) await this.offer(this.waiting, false);
  }

  // manual: the person asked (menu), so it shows even with a film open.
  async offer(manifest, manual) {
    this.waiting = null;
    if (!this.d.canShow() || (!manual && this.d.filmOpen())) { this.waiting = manifest; return; }
    await this.dialog(async () => {
      if (await this.d.ask(words('offer', { current: this.d.current, manifest }))) this.d.openUrl(manifest.url);
      else this.d.store.set(manifest.version);
    });
  }

  async dialog(show) {
    if (this.showing || !this.d.canShow()) return;
    this.showing = true;
    try { await show(); } finally { this.showing = false; }
  }
}

module.exports = { MANIFEST_PATH, compare, downloadUrl, parseManifest, decide, words, Updater };
