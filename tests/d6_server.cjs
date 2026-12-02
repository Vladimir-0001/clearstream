// Day 6, server team (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple", docs/LIBRARY-HEALTH.md "Day 6"): the
// administrator's "Copy again for Apple" on a film's title page, and Settings → Library health's "N of M files checked".
// The whole real web app in headless Chrome (tests/sheet_browser.js), every API answer canned here, real clicks.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d6_server.cjs. Skipped without Chrome or Chromium.
// 1  a film marked for everyone: the administrator sees why and when, and the button clears it (DELETE copy-refused),
//    then says what it did, and what it can't reach (the device's own memory);
// 2  one account's own mark is named as that: "Apple devices on one account";
// 3  a failed clear says so and leaves the button to try again; nothing claims it was cleared;
// 4  no control without a mark, nor for a member (even if an answer carried one), and no extra request for it;
// 5  Library health counts "checked" from the server: an unchecked file a player reported is a warning, not a check.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: 'A test film.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [], episodes: [] };
const MEDIA = { id: 42, title: 'Sandbox.Film.2024.1080p.x265.mkv', rel_path: 'Films/Sandbox.Film.2024.1080p.x265.mkv', kind: 'video',
  size: 2e9, browser_playable: false, mime: 'video/x-matroska' };
const AVAIL = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: now, version: 'v1' };
const INFO = { mode: 'remux', reason: 'Copied', duration: 5844, audio: [], video: { codec: 'hevc' }, convertible: true };

function answers(copyRefused, overrides = {}) {
  return {
    '/api/auth/session': ADMIN,
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
    [`/api/entertainment/availability/movie/${FILM.id}`]: AVAIL,
    '/api/media/42/playback-info': () => ({ ...INFO, copy_refused: copyRefused() }),
    '/api/playback/42': { position: 0, duration: 0 },
    '/api/media/42/warm': reply(204),
    ...overrides,
  };
}
const sheet = (b) => b.open(`#/title/movie/${FILM.id}`).then(() =>
  b.waitFor(() => document.querySelector('#title-dialog[open] .local-match'), { what: 'the library copy' }));
const text = (b) => b.evaluate(() => document.querySelector('.copy-again:not([hidden])')?.innerText.replace(/\s+/g, ' ').trim() ?? null);

test('1. a film marked for everyone: the reason, when, and the button clears it', { skip }, async () => {
  let marks = { at: now - 7200, everyone: true, accounts: 2 };
  const b = await launch({ answers: answers(() => marks, {
    '/api/media/42/copy-refused': (req) => {
      if (req.method !== 'DELETE') return reply(405);
      marks = null;
      return reply(204);
    },
  }) });
  try {
    await sheet(b);
    await b.waitFor(() => document.querySelector('.copy-again:not([hidden]) button'), { what: 'the control' });
    assert.equal(await text(b), 'Apple devices convert this copy: an Apple device couldn’t play its copied video (2 hours ago). Copy again for Apple');
    await b.click('.copy-again button');
    await b.waitFor(() => /^Cleared\./.test(document.querySelector('.copy-again')?.innerText ?? ''), { what: 'cleared' });
    assert.equal(b.requests.filter((r) => r.path === '/api/media/42/copy-refused' && r.method === 'DELETE').length, 1);
    assert.equal(await text(b), 'Cleared. Apple devices get the copied video again; a device that couldn’t play it remembers that and keeps converting it for up to 30 days.');
    assert.equal(await b.evaluate(() => document.querySelector('.copy-again [role=status]') !== null), true, 'announced');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('2. one account\'s own mark is named as that', { skip }, async () => {
  const b = await launch({ answers: answers(() => ({ at: now - 120, everyone: false, accounts: 1 })) });
  try {
    await sheet(b);
    await b.waitFor(() => document.querySelector('.copy-again:not([hidden])'), { what: 'the control' });
    assert.match(await text(b), /^Apple devices on one account convert this copy: an Apple device couldn’t play its copied video \(2 min ago\)\./);
  } finally {
    await b.close();
  }
});

test('3. a failed clear says so and the button can be pressed again', { skip }, async () => {
  const b = await launch({ answers: answers(() => ({ at: now - 60, everyone: true, accounts: 1 }), {
    '/api/media/42/copy-refused': reply(500, { detail: 'boom' }),
  }) });
  try {
    await sheet(b);
    await b.waitFor(() => document.querySelector('.copy-again:not([hidden]) button'), { what: 'the control' });
    await b.click('.copy-again button');
    await b.waitFor(() => document.body.textContent.includes('The server had a problem. Try again.'), { what: 'the error toast' });
    await b.waitFor(() => document.querySelector('.copy-again button')?.disabled === false, { what: 'pressable again' });
    assert.doesNotMatch(await text(b), /Cleared/);
  } finally {
    await b.close();
  }
});

test('4. no control without a mark or for a member, and no extra request for it', { skip }, async () => {
  for (const [who, session, marks] of [['admin, unmarked', ADMIN, null],
    ['member', DEFAULTS['/api/auth/session'], { at: now - 60, everyone: true, accounts: 1 }]]) {
    const b = await launch({ answers: answers(() => marks, { '/api/auth/session': session }) });
    try {
      await sheet(b);
      for (let i = 0; i < 100 && !b.requests.some((r) => r.path === '/api/media/42/playback-info'); i++)
        await new Promise((r) => setTimeout(r, 50));
      await new Promise((r) => setTimeout(r, 500)); // the plan's answer has been read
      assert.equal(await b.evaluate(() => document.querySelectorAll('.copy-again').length), who === 'member' ? 0 : 1, who);
      assert.equal(await text(b), null, `${who}: nothing shown`);
      assert.equal(b.requests.filter((r) => r.path === '/api/media/42/playback-info').length, 1, `${who}: the warm plan only`);
    } finally {
      await b.close();
    }
  }
});

test('5. Library health: "checked" is the server\'s, so a reported unchecked file is not counted as checked', { skip }, async () => {
  const health = { counts: { ok: 0, warning: 1, bad: 0, unreadable: 0, unchecked: 13 }, total: 14, checked: 0, version: 1, checking: null,
    items: [{ id: 42, title: 'Sandbox Film', subtitle: null, media_kind: 'video', size: 1000, status: 'warning', checked_at: null,
      rel_path: MEDIA.rel_path, unchecked: true, replace: { kind: 'movie', title_id: null, season: null, episode: null, query: 'Sandbox Film' },
      issues: [{ code: 'played_damage', severity: 'warning', message: 'This copy may glitch around 47:09 (a player couldn’t play through it)', at_seconds: 2829 }],
      played: [{ at_seconds: 2829, reporters: 1, reports: 1, confirmed: true, reported_at: now - 60 }] }] };
  const b = await launch({ answers: { '/api/auth/session': ADMIN, '/api/health': health } });
  try {
    await b.open('#/settings');
    await b.waitFor(() => document.querySelector('.health-list .health-row'), { what: 'the health list' });
    const summary = await b.evaluate(() => document.querySelector('.health-list > p').textContent);
    assert.equal(summary, '0 of 14 files checked · none damaged · 1 with possible problems');
  } finally {
    await b.close();
  }
});
