// Bugfinder #87 (docs/ANOTHER-COPY.md): a film's page offers another copy in three plain choices, and two copies kept
// together say which screens play each. The real web app in headless Chrome, every API request answered here; no
// download starts. Run: node --test tests/d87_another_copy_browser.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome();
const FILM = { id: 'tt0000087', kind: 'movie', title: 'Sandbox Film', year: '2016', description: 'A film.', poster: null, backdrop: null,
  genres: [], cast: [], directors: [], runtime: '100 min', episodes: [] };
const copy = (id, rel, size, extra = {}) => ({ media: { id, title: rel, rel_path: `Films/${rel}`, kind: 'video', size, browser_playable: true, mime: 'video/mp4' },
  season: null, episodes: [], position: 0, duration: 0, added_by: null, ...extra });
const avail = (copies, on = true) => ({ local: copies, downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  another_copy: on, summary: { seasons: 0, ready: copies.length, specials_ready: 0, missing: 0, downloading: 0, upcoming: 0, unknown: 0, total: 1, complete: true } });
const release = (title, resolution, size, rank) => ({ title, provider: 'catalog_index', torrent_url: `tok-${rank}`, availability: { level: 'good', label: '9 sharing' },
  compat: { level: 'good' }, tier_label: `${resolution}p`, confidence: {}, size_bytes: size, quality: { resolution }, play_rank: rank });
const CHOICES = { title: FILM, complete: true, settled: true, sources: 1, errors: [], packs: [], excluded: {}, queries: [], local: null, choices: [
  { recommended: true, label: '2160p', release: release('Sandbox.Film.2016.2160p', 2160, 9e9, 1), alternates: [release('Sandbox.Film.2016.720p', 720, 6e8, 2)] }] };

async function page(copies, on, posted = [], { refuse = false, storage, more = {} } = {}) {
  const b = await launch({ viewport: { width: 1280, height: 800 }, storage, answers: {
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM, [`/api/entertainment/availability/movie/${FILM.id}`]: avail(copies, on),
    [`/api/follows/${FILM.id}`]: { following: false }, [`/api/entertainment/releases/movie/${FILM.id}`]: CHOICES,
    '/api/torrents/from-result': (req) => {
      posted.push(req.body || {});
      return refuse ? reply(409, { detail: 'Files with these names are already in the downloads folder.' }) : { info_hash: 'a'.repeat(40) };
    }, ...more } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelectorAll('#title-dialog[open] .local-match').length > 0, { timeout: 10000, what: 'the copies listed' });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

test('Get another copy: three choices with size and purpose; the sharper one confirms with "your copy stays" and sends another_of', { skip }, async () => {
  const posted = [];
  const b = await page([copy(7, 'Sandbox.Film.2016.1080p.mkv', 2e9)], true, posted);
  try {
    await b.click('#title-dialog .another-copy button');
    await b.waitFor(() => document.querySelectorAll('#title-dialog .another-choice').length === 3, { timeout: 10000, what: 'three choices' });
    const words = await b.evaluate(() => [...document.querySelectorAll('#title-dialog .another-copy')].map((n) => n.innerText).join('\n'));
    assert.match(words, /Your copy stays\. Both copies share one place\./);
    assert.match(words, /Sharper picture, bigger file\n2160p · 8\.4 GB · for TVs and projectors/);
    assert.match(words, /Smaller, better for phones\n720p · 572 MB · quicker to start on the go/);
    assert.match(words, /Different subtitles or sound\npick from every version/);
    assert.equal(posted.length, 0, 'nothing downloads before the confirm');
    await b.click('#title-dialog .another-choice');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the usual confirm' });
    assert.match(await b.evaluate(() => document.querySelector('#release-note').textContent), /The copy you have stays\. Both copies share one place/);
    await b.evaluate(() => { document.querySelector('#release-attest').checked = true; document.querySelector('#release-form').requestSubmit(); });
    await b.waitFor(() => !document.querySelector('#release-dialog[open]'), { what: 'the add' });
    assert.equal(posted.length, 1);
    assert.equal(posted[0].another_of, 7);
    assert.equal(posted[0].size_bytes, 9e9);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// #1166 r1 blocker: a refused "Get another copy" add must say so, never quietly play the copy already here.
test('a refused another-copy add shows the refusal and plays nothing', { skip }, async () => {
  const posted = [];
  const b = await page([copy(7, 'Sandbox.Film.2016.1080p.mkv', 2e9)], true, posted,
    { refuse: true, storage: { 'clearstream.rights.sbx-member': '1' } });
  try {
    await b.click('#title-dialog .another-copy button');
    await b.waitFor(() => document.querySelectorAll('#title-dialog .another-choice').length === 3, { timeout: 10000, what: 'three choices' });
    await b.click('#title-dialog .another-choice');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'), { what: 'the usual confirm' });
    await b.evaluate(() => { document.querySelector('#release-attest').checked = true; document.querySelector('#release-form').requestSubmit(); });
    const words = await b.waitFor(() => document.querySelector('#player-dialog[open]') ? 'PLAYER' :
      document.querySelector('#release-dialog[open] #release-error')?.textContent.trim(),
    { timeout: 10000, what: 'the refusal (before: the dialog closed and the copy here played)' });
    assert.match(words, /already in the downloads folder/);
    await new Promise((r) => setTimeout(r, 1000));
    assert.equal(await b.evaluate(() => !!document.querySelector('#player-dialog[open]')), false, 'nothing plays');
    assert.equal(posted.length, 1, 'no other copy is asked for');
    assert.equal(posted[0].another_of, 7);
  } finally {
    await b.close();
  }
});

test('two kept copies say which screens play each; off switch offers nothing', { skip }, async () => {
  const b = await page([copy(7, 'Sandbox.Film.2016.2160p.mkv', 9e9, { kept_copy: true }), copy(8, 'Sandbox.Film.2016.720p.mkv', 6e8, { kept_copy: true })], false);
  try {
    const rows = await b.evaluate(() => [...document.querySelectorAll('#title-dialog .local-match')].map((n) => n.innerText));
    assert.equal(rows.length, 2);
    assert.match(rows.find((r) => /8\.4 GB/.test(r)) ?? rows.join(' | '), /Plays on TVs, projectors and computers/);
    assert.match(rows.find((r) => /572 MB/.test(r)) ?? rows.join(' | '), /Plays on phones/);
    assert.equal(await b.evaluate(() => document.querySelectorAll('#title-dialog .another-copy').length), 0, 'off: no offer');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// docs/LIBRARY-HEALTH.md "Switch copy", round 2 of #1215: a member who switched away and closed the player undoes it
// on the title page. Only their passed copy gets Use again (no administrator's "Stop using this copy"); the press
// keeps that copy for them and the note goes.
test('a member\'s passed copy reads "Passed over for you" with Use again, which keeps it', { skip }, async () => {
  const sent = [];
  const b = await page([copy(8, 'Sandbox.Film.2016.720p.mkv', 6e8), copy(7, 'Sandbox.Film.2016.2160p.mkv', 9e9, { passed: true, health_behind: true })],
    false, [], { more: { '/api/playback/7/copy-kept': (req) => { sent.push({ method: req.method, body: req.body }); return reply(204); } } });
  try {
    const before = await b.evaluate(() => document.querySelector('#title-dialog').innerText);
    assert.match(before, /Passed over for you/);
    assert.doesNotMatch(before, /Stop using this copy/, 'a member never gets the household mark');
    assert.equal(await b.evaluate(() => [...document.querySelectorAll('#title-dialog .copy-again button')].map((n) => n.textContent).join('|')), 'Use again');
    await b.evaluate(() => document.querySelector('#title-dialog .copy-again button').click());
    await b.waitFor(() => !/Passed over for you/.test(document.querySelector('#title-dialog').innerText), { timeout: 5000, what: 'the note gone' });
    assert.deepEqual(sent, [{ method: 'PUT', body: { kept: true } }]);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
