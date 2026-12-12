// Day 7, server team (docs/SECURITY.md "Day 7: server"): the web app's side of three server fixes. The whole real web
// app in headless Chrome (tests/sheet_browser.js), every API answer canned here, real clicks.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d7_server.cjs. Skipped without Chrome or Chromium.
// 1  "Copy again for Apple" whose clear couldn't be saved (503): the server's words, the button to try again, and
//    nothing claims it was cleared;
// 2  U6-7: the last Clear of a file takes it off the Library health list; the focus goes to the next file's heading
//    (not to the page), and the page doesn't jump;
// 3  the last Clear of the only file: the focus goes to the summary line;
// 4  a sign-in that takes longer than 3 s says "Still signing in…"; a quick answer never does.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

// ----- 1. Copy again for Apple: a clear that couldn't be saved

const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: 'A test film.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [], episodes: [] };
const MEDIA = { id: 42, title: 'Sandbox.Film.2024.1080p.x265.mkv', rel_path: 'Films/Sandbox.Film.2024.1080p.x265.mkv', kind: 'video',
  size: 2e9, browser_playable: false, mime: 'video/x-matroska' };
const AVAIL = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: now, version: 'v1' };
const INFO = { mode: 'remux', reason: 'Copied', duration: 5844, audio: [], video: { codec: 'hevc' }, convertible: true };
// The server's words (app/routers/media.py COPY_AGAIN_NOT_STORED).
const NOT_STORED = 'Apple devices get the copied video again for now, but the change couldn’t be saved, so the mark comes back when the server restarts. Try again in a moment.';

test('1. a clear that couldn\'t be saved says so, and the button stays to try again', { skip }, async () => {
  let deletes = 0;
  const b = await launch({ answers: {
    '/api/auth/session': ADMIN,
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
    [`/api/entertainment/availability/movie/${FILM.id}`]: AVAIL,
    '/api/media/42/playback-info': { ...INFO, copy_refused: { at: now - 600, everyone: true, accounts: 2 } },
    '/api/playback/42': { position: 0, duration: 0 },
    '/api/media/42/warm': reply(204),
    '/api/media/42/copy-refused': (req) => {
      if (req.method !== 'DELETE') return reply(405);
      deletes++;
      return deletes === 1 ? reply(503, { detail: NOT_STORED }) : reply(204);
    },
  } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelector('.copy-again:not([hidden]) button'), { what: 'the control' });
    await b.click('.copy-again button');
    await b.waitFor(() => document.querySelector('.copy-again [role=status]:not([hidden])'), { what: 'the note' });
    const shown = await b.evaluate(() => ({ note: document.querySelector('.copy-again [role=status]').textContent,
      text: document.querySelector('.copy-again').innerText, disabled: document.querySelector('.copy-again button')?.disabled }));
    assert.equal(shown.note, NOT_STORED);
    assert.doesNotMatch(shown.text, /^Cleared\./, 'not claimed cleared');
    assert.equal(shown.disabled, false, 'pressable again');
    await b.click('.copy-again button');
    await b.waitFor(() => /^Cleared\./.test(document.querySelector('.copy-again')?.innerText ?? ''), { what: 'cleared' });
    assert.equal(deletes, 2);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// ----- 2, 3. Library health keeps the focus after a file's last Clear

function item(id, title, played) {
  return { id, title, subtitle: null, media_kind: 'video', size: 1000, status: 'warning', checked_at: now - 50,
    rel_path: `Films/${title}.mkv`, replace: { kind: 'movie', title_id: null, season: null, episode: null, query: title },
    issues: [{ code: 'played_damage', severity: 'warning', message: 'This copy may glitch around 1:00 (a player couldn’t play through it)', at_seconds: 60 }],
    played };
}
const spot = (at) => ({ at_seconds: at, reporters: 1, reports: 1, confirmed: false, reported_at: now - 60 });

async function healthWith(files, viewport) {
  let listed = files;
  const answers = {
    '/api/auth/session': ADMIN,
    '/api/health': () => ({ counts: { ok: 10, warning: listed.length, bad: 0, unreadable: 0, unchecked: 0 }, total: 10 + listed.length,
      checked: 10 + listed.length, version: 1, checking: null, items: listed }),
  };
  for (const f of files) {
    answers[`/api/media/${f.id}/health/played?at=60`] = (req) => {
      if (req.method !== 'DELETE') return reply(405);
      listed = listed.filter((x) => x.id !== f.id);
      return reply(204);
    };
  }
  const b = await launch({ answers, viewport });
  await b.open('#/settings');
  await b.waitFor(() => document.querySelector('.health-list .health-row'), { what: 'the health list' });
  await b.click('.health-list summary'); // day 30: the rows sit behind "Files to look at"
  return b;
}

test('2. the last Clear of a file: the focus goes to the next file, and the page stays put', { skip }, async () => {
  const files = ['Alpha', 'Bravo', 'Charlie', 'Delta'].map((t, i) => item(100 + i, `${t} Film`, [spot(60)]));
  const b = await healthWith(files, { width: 1280, height: 500 });
  try {
    const sel = '.health-row[data-id="101"] .health-spot button[aria-label="Clear the spot at 1:00"]';
    await b.evaluate(() => addEventListener('mousedown', () => { window.__pressedAt = document.scrollingElement.scrollTop; }, { once: true }));
    await b.click(sel);
    await b.waitFor(() => !document.querySelector('.health-row[data-id="101"]'), { what: 'Bravo off the list' });
    await wait(150);
    const before = await b.evaluate(() => document.scrollingElement.scrollTop);
    const pressed = await b.evaluate(() => window.__pressedAt);
    assert.ok(pressed > 0, 'the page was scrolled down to the button');
    // Where it was when Clear was pressed; the removed row can only pull the page's end up (the browser's clamp).
    assert.ok(Math.abs(before - pressed) < 60, `the page moved from ${pressed} to ${before}`);
    const focused = await b.evaluate(() => ({ text: document.activeElement?.textContent, row: document.activeElement?.closest('.health-row')?.dataset.id }));
    assert.deepEqual(focused, { text: 'Charlie Film', row: '102' }, 'the next file\'s heading, not the page');
    const top = await b.evaluate(() => { const r = document.activeElement.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; });
    assert.ok(top, 'in view');
    await wait(300);
    assert.equal(await b.evaluate(() => document.scrollingElement.scrollTop), before, 'no jump afterwards');
    // The last file in the list: the one before it.
    await b.click('.health-row[data-id="103"] .health-spot button[aria-label="Clear the spot at 1:00"]');
    await b.waitFor(() => !document.querySelector('.health-row[data-id="103"]'), { what: 'Delta off the list' });
    await b.waitFor(() => document.activeElement?.closest('.health-row')?.dataset.id === '102', { what: 'focus on Charlie' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('3. the last Clear of the only file: the focus goes to the summary', { skip }, async () => {
  const b = await healthWith([item(100, 'Alpha Film', [spot(60)])]);
  try {
    await b.click('.health-spot button[aria-label="Clear the spot at 1:00"]');
    await b.waitFor(() => !document.querySelector('.health-list .health-row'), { what: 'the list empty' });
    await b.waitFor(() => document.activeElement?.matches('.health-list > p'), { what: 'focus on the summary' });
    assert.match(await b.evaluate(() => document.activeElement.textContent), /^10 of 10 files checked · none damaged$/);
  } finally {
    await b.close();
  }
});

// ----- 4. Still signing in…

const SIGNED_OUT = { authenticated: false, setup_required: false, username: null, csrf_token: null, admin: false };

async function signIn(answer) {
  const b = await launch({ answers: { '/api/auth/session': SIGNED_OUT, '/api/auth/login': answer } });
  const loaded = new Promise((resolve) => setTimeout(resolve, 0));
  await b.send('Page.navigate', { url: 'http://clearstream.test/#/home' });
  await loaded;
  await b.waitFor(() => document.querySelector('#view-login:not([hidden]) #login-form'), { what: 'the sign-in form' });
  await b.evaluate(() => { document.querySelector('#login-user').value = 'rowan'; document.querySelector('#login-pass').value = 'a-password-1234'; });
  await b.click('#login-form button[type=submit]');
  return b;
}
const buttonText = (b) => b.evaluate(() => document.querySelector('#login-form button[type=submit]').textContent.trim());

test('4. a slow sign-in says it is still signing in; a quick one never does', { skip }, async () => {
  let release;
  const held = new Promise((r) => { release = r; });
  const slow = await signIn(async () => { await held; return reply(401, { detail: 'Wrong username or password.' }); });
  try {
    await slow.waitFor(() => document.querySelector('#login-form button[aria-busy=true]'), { what: 'busy' });
    assert.equal(await buttonText(slow), 'Signing in…');
    await wait(2000);
    assert.equal(await buttonText(slow), 'Signing in…', 'not before 3 s');
    await slow.waitFor(() => document.querySelector('#login-form button[type=submit]').textContent.includes('Still signing in…'), { what: 'still', timeout: 3000 });
    assert.equal(await slow.evaluate(() => document.querySelector('#login-error').textContent), '', 'the error line is for errors');
    release();
    await slow.waitFor(() => !document.querySelector('#login-form button[aria-busy=true]'), { what: 'answered' });
    assert.equal(await buttonText(slow), 'Sign in');
  } finally {
    release();
    await slow.close();
  }
  const quick = await signIn(async () => { await wait(300); return reply(401, { detail: 'Wrong username or password.' }); });
  try {
    await quick.waitFor(() => !document.querySelector('#login-form button[aria-busy=true]') && document.querySelector('#login-error').textContent,
      { what: 'answered' });
    await wait(3500);
    assert.equal(await buttonText(quick), 'Sign in', 'the timer ended with the answer');
  } finally {
    await quick.close();
  }
});
