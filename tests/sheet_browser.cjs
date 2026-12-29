// The title-sheet browser harness (tests/sheet_browser.js; docs/SANDBOX.md "Day 4: the sheet browser"): the whole
// real web app in headless Chrome, every API answer canned here, real keys and clicks.
// Run: node --test tests/sheet_browser.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI). Skipped without Chrome or Chromium.
// 1  the harness: the app starts signed in on canned answers, unanswered paths are listed, page errors are kept;
// 2  the day-3 episode rows (d3_sheet.cjs ran them as a cut-out block) in the real sheet: E2's finished lookup says
//    "Not available right now", and Check again, pressed with the keyboard, keeps the focus in its row, moves it to
//    Get & play when a copy turns up, and announces it once;
// 3  Tab order inside the open sheet stays in the sheet (or the browser's own UI), never the page behind it.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';

const ep = (n) => ({ season: 1, episode: n, title: `Episode ${n}`, released: `2024-01-0${n}T00:00:00.000Z`, overview: '' });
const TITLE = { id: 'tt0000001', kind: 'series', title: 'Sandbox Show', year: '2024', description: 'A test show.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [], episodes: [ep(1), ep(2), ep(3)] };
const AVAIL = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 1795296488, version: 'v1',
  episodes: [1, 2, 3].map((n) => ({ ...ep(n), status: 'missing', media_ids: [] })),
  summary: { ready: 0, missing: 3, downloading: 0, upcoming: 0, unknown: 0, total: 3, specials_ready: 0, seasons: 1, complete: true } };
const none = (n) => ({ title: { id: TITLE.id, kind: 'series', title: TITLE.title }, target: { season: 1, episode: n, label: `S01E0${n}` },
  choices: [], packs: [], errors: [], complete: true, settled: true, sources: 1, confident: false, local: null });
const found = (n) => ({ ...none(n), choices: [{ recommended: true, alternates: [], release: { title: `Sandbox.Show.S01E0${n}.1080p.WEB`,
  provider: 'catalog_index', torrent_url: `tok-${n}`, availability: { level: 'good', label: '14 sharing' }, confidence: {}, size_bytes: 1e9,
  quality: { resolution: 1080 } } }] });

// A sheet for the show: E1 not looked up yet, E2 looked up (nothing), E3 the main action's lookup (nothing).
function answers(overrides = {}) {
  const releases = { 1: none(1), 2: none(2), 3: none(3) };
  return {
    [`/api/entertainment/title/series/${TITLE.id}`]: TITLE,
    [`/api/entertainment/availability/series/${TITLE.id}`]: AVAIL,
    [`/api/entertainment/releases/series/${TITLE.id}`]: (req) => releases[new URLSearchParams(req.query).get('episode')] ?? none(0),
    releases,
    ...overrides,
  };
}

test('1. the app starts signed in on canned answers; unanswered paths and page errors are kept', { skip }, async () => {
  const b = await launch({ answers: { '/api/media/9/display': reply(500, { detail: 'boom' }) } });
  try {
    await b.open('#/home');
    assert.ok(b.requests.some((r) => r.path === '/api/auth/session'), 'it asked who is signed in');
    assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), true, 'not the sign-in screen');
    const status = await b.evaluate(async () => (await fetch('/api/media/9/display')).status);
    assert.equal(status, 500, 'reply(status, body) answers with that status');
    await b.evaluate(() => fetch('/api/nowhere?x=1'));
    assert.ok(b.unanswered.includes('GET /api/nowhere?x=1'));
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('2. Check again with the keyboard: the focus stays in its row, moves to Get & play when a copy turns up, said once', { skip }, async () => {
  const a = answers();
  const b = await launch({ answers: a });
  try {
    await b.open(`#/title/series/${TITLE.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="1:3"]'), { what: 'the episode rows' });
    // The main action (E1) looked itself up: nothing. The episode rows: E1 follows it, E2 and E3 were never asked.
    await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="1:1"] [data-row=again]'), { what: 'E1 to say "Not available"' });
    const state = (n) => b.evaluate((k) => document.querySelector(`[data-ep="1:${k}"] .episode-state`)?.textContent ?? null, n);
    assert.equal(await state(1), 'Not available right now');
    // The keyboard: focus E1's Check again, then a copy turns up and Enter checks again.
    await b.evaluate(() => document.querySelector('[data-ep="1:1"] [data-row=again]').focus());
    a.releases[1] = found(1);
    await b.announcements({ clear: true });
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('[data-ep="1:1"] [data-row=get]'), { what: 'E1 to offer Get & play' });
    const focus = await b.focused();
    assert.deepEqual([focus.ep, focus.row, focus.dialog], ['1:1', 'get', 'title-dialog'], 'the focus went to the row’s new button');
    await b.waitFor(() => window.__sbxLive.some((a) => /a copy was found/.test(a.text)), { what: 'the news' });
    const said = (await b.announcements()).filter((x) => /S1 E1/.test(x.text)).map((x) => x.text);
    assert.deepEqual(said, ['S1 E1: a copy was found. Get & play is ready.'], 'announced once, politely');
    assert.ok(b.requests.some((r) => /episode=1/.test(r.query) && /refresh=true|refresh=1/.test(r.query)), 'Check again asked afresh');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('3. Tab and Shift+Tab inside the open sheet never reach the page behind it', { skip }, async () => {
  const b = await launch({ answers: answers() });
  try {
    await b.open(`#/title/series/${TITLE.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="1:1"] button'), { what: 'the episode rows' });
    const forward = await b.tab(25);
    const back = await b.tab(10, { shift: true });
    // Past the last control a modal dialog hands the focus to the browser's own UI (<body> in the page), then back to
    // the first: never to the page behind the sheet.
    for (const f of [...forward, ...back]) if (f.tag !== 'body') assert.equal(f.dialog, 'title-dialog', `focus left the sheet: ${JSON.stringify(f)}`);
    assert.ok(new Set(forward.map((f) => f.name)).size > 3, 'Tab moved through several controls');
  } finally {
    await b.close();
  }
});

test('Choose a version distinguishes unshared copies, an outage and rejected matches for a member', { skip }, async () => {
  const a = answers();
  const first = found(1);
  const choice = first.choices[0];
  choice.recommended = false;
  choice.label = '1080p';
  Object.assign(choice.release, { availability: { level: 'none', label: 'Not shared' }, compat: { level: 'browser' } });
  a.releases[1] = { ...first, excluded: {}, seen: 1, queries: [] };
  const b = await launch({ answers: a });
  try {
    await b.open(`#/title/series/${TITLE.id}`);
    await b.click('[data-ep="1:1"] [data-row=choose]');
    const text = () => b.evaluate(() => document.querySelector('.chooser').textContent);
    await b.waitFor(() => document.querySelector('.chooser .choice.is-unavailable'), { what: 'an unshared copy' });
    assert.match(await text(), /No one is sharing/);

    a.releases[1] = { ...none(1), excluded: {}, seen: 0, queries: [{ error: 'timeout' }],
      errors: [{ provider: 'AdminOnly', message: 'SourceDetail' }] };
    await b.click('.chooser .diag-actions button');
    await b.waitFor(() => document.querySelector('.chooser .empty button'), { what: 'an outage with a retry' });
    assert.match(await text(), /We couldn’t check for Sandbox Show S1 E1/);
    assert.doesNotMatch(await text(), /AdminOnly|SourceDetail|No match/);

    a.releases[1] = { ...none(1), excluded: { ambiguous: 1, wrong_episode: 2 }, seen: 3, queries: [] };
    await b.click('.chooser .empty button');
    await b.waitFor(() => document.querySelector('.chooser .empty h2')?.textContent === 'No exact match found',
      { what: 'a completed search with no match' });
    assert.match(await text(), /No match for Sandbox Show S1 E1 in 3 results\. 2 other episodes or seasons, 1 unclear title/);
    assert.doesNotMatch(await text(), /Try again in a minute|AdminOnly|SourceDetail/);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a healthy film can be replaced by choice, with a warning before any download', { skip }, async () => {
  const film = { ...TITLE, kind: 'movie', title: 'Sandbox Film', episodes: [] };
  const media = { id: 62, title: 'Sandbox.Film.2024.1080p.mkv', rel_path: 'films/sandbox.mkv', kind: 'video',
    size: 2e9, browser_playable: true, mime: 'video/mp4' };
  const local = { media, season: null, episodes: [], position: 245, duration: 6000, added_by: null };
  const reason = 'Subtitles can’t be turned off';
  const r = { ...found(1).choices[0].release, title: 'Sandbox.Film.2024.HC', tier_label: 'Full HD',
    member_label: 'Full HD', compat: { level: 'browser' }, manual_only: reason };
  const lookup = { ...none(1), title: film, target: {}, excluded: {}, seen: 1, queries: [], packs: [],
    choices: [{ label: 'Full HD', tier: '1080', release: r, alternates: [] }] };
  const b = await launch({ mobile: true, viewport: { width: 390, height: 844 }, answers: {
    [`/api/entertainment/title/movie/${film.id}`]: film,
    [`/api/entertainment/availability/movie/${film.id}`]: { ...AVAIL, local: [local], episodes: [] },
    [`/api/entertainment/releases/movie/${film.id}`]: lookup,
    '/api/media/62/playback-info': { direct: true, audio: [{ language: 'pol', channels: 6 }] },
    '/api/media/62/subtitles': [],
  } });
  try {
    await b.open(`#/title/movie/${film.id}`);
    const button = '#title-dialog[open] [data-row=replace]';
    await b.waitFor(() => document.querySelector('#title-dialog[open] .local-match'), { what: 'existing film' });
    assert.match(await b.evaluate((sel) => document.querySelector(sel)?.textContent || '', button), /Find another copy/);
    await b.click(button);
    await b.waitFor(() => document.querySelector('.chooser .choice'), { what: 'manual choice' });
    assert.match(await b.evaluate(() => document.querySelector('.chooser .choice').textContent), /Subtitles can’t be turned off/);
    assert.equal(await b.evaluate(() => document.querySelectorAll('.chooser .is-recommended').length), 0);
    await b.click('.chooser .choice-row button');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'confirmation' });
    assert.ok(await b.evaluate((text) => document.querySelector('#release-note').textContent.includes(text), reason));
    assert.equal(b.requests.some((req) => req.path.includes('/from-result') || req.path.includes('/cancel')), false);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// Bugfinder #119: a gate's Chrome died at start and the error said only "pipe error ECONNRESET". Now a Chrome that goes
// away while starting says how it ended (its exit code, or the signal that killed it) and its last stderr lines.
test('a Chrome that dies while starting says how it ended and its last words', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-fake-chrome-'));
  const was = process.env.CHROME;
  const fake = (name, body) => { const f = path.join(dir, name); fs.writeFileSync(f, `#!/bin/sh\n${body}\n`, { mode: 0o755 }); return f; };
  try {
    process.env.CHROME = fake('exits', 'echo "starting up" >&2\necho "FATAL: out of shared memory" >&2\nexit 7');
    await assert.rejects(launch(), (e) => /Chrome ended: 7; it said: starting up \/ FATAL: out of shared memory/.test(e.message)
      || assert.fail(e.message));
    process.env.CHROME = fake('killed', 'kill -KILL $$');
    await assert.rejects(launch(), (e) => /Chrome ended: SIGKILL; it said nothing/.test(e.message) || assert.fail(e.message));
    // Alive after its pipes went: close() kills it, and the error says the harness did, not an outside kill.
    process.env.CHROME = fake('hangs', 'exec 3>&- 4>&-\necho "closed my pipes" >&2\nexec sleep 20');
    await assert.rejects(launch(), (e) => /Chrome ended: still running after 3 s, killed by the harness; it said: closed my pipes/
      .test(e.message) || assert.fail(e.message));
  } finally {
    if (was === undefined) delete process.env.CHROME; else process.env.CHROME = was;
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
