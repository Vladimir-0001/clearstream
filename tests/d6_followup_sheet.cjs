// Day 6 follow-up, player team: "Choose a version" names a pack's real span (docs/CATALOG.md "Day 6: what a pack
// spans"). User team U6-4: Mr Halfway S3 E2's only card was "Seasons 1–3" (no size), under "Whole season 3" and
// "Your sources only have Mr Halfway as a season download".
// Run: node --test tests/d6_followup_sheet.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI). The browser test is skipped without
// Chrome or Chromium.
// P1  packWords: one season, several seasons, the whole series, a mix, a film's collections
// P2  the real sheet (tests/sheet_browser.js): S3 E2 with only a seasons 1–3 pack, its size when known
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { between } = require('./player_harness.js');
const { launch, chrome } = require('./sheet_browser.js');

const words = () => {
  const ctx = vm.createContext({});
  vm.runInContext(between('function packSpan(', '// ---------- press play ----------'), ctx);
  return ctx;
};
const pack = (kind, seasons, extra = {}) => ({ recommended: false, alternates: [], release: { kind, seasons, ...extra } });
const EP = { season: 3, episode: 2 };

test('P1. the packs heading, its line and the empty words follow what the packs span', () => {
  const { packWords } = words();
  const what = 'Mr Halfway S3 E2';
  const multi = packWords([pack('series', [1, 2, 3])], EP, what);
  assert.equal(multi.heading, 'Seasons 1–3', 'not "Whole season 3"');
  assert.equal(multi.empty, 'Your sources only have Mr Halfway S3 E2 in a download of seasons 1–3. It’s listed below.');
  assert.match(multi.line, /^One larger download with every episode of seasons 1–3\./);
  const season = packWords([pack('season', [3]), pack('season', [3])], EP, what);
  assert.equal(season.heading, 'All of season 3');
  assert.equal(season.empty, 'Your sources only have Mr Halfway S3 E2 in a download of all of season 3. They’re listed below.');
  assert.match(season.line, /^Larger downloads with every episode of all of season 3\./);
  assert.equal(packWords([pack('series', [3])], EP, what).heading, 'All of season 3', 'a "series" pack of one season');
  const whole = packWords([pack('series', [])], EP, what);
  assert.equal(whole.heading, 'Whole series');
  assert.match(whole.empty, /in a download of the whole series\./);
  const mixed = packWords([pack('season', [3]), pack('series', [1, 2, 3])], EP, what);
  assert.equal(mixed.heading, 'Bigger downloads', 'neither span claimed for both');
  assert.match(mixed.empty, /in a download of a season or more\. They’re listed below\.$/);
  const film = packWords([pack('series', [])], null, 'Alien (1979)');
  assert.equal(film.heading, 'Collections');
  assert.doesNotMatch(film.line + film.empty, /episode|season/i, 'a film’s collection says nothing of episodes');
});

// ---------- P2: the real sheet

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt8100001';
const ep = (n) => ({ season: 3, episode: n, title: `Episode ${n}`, released: `2021-05-0${n}T00:00:00.000Z`, overview: '' });
const TITLE = { id: ID, kind: 'series', title: 'Mr Halfway', year: '2018', description: 'A test show.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [], episodes: [ep(1), ep(2)] };
const AVAIL = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 1795296488, version: 'v1',
  episodes: [1, 2].map((n) => ({ ...ep(n), status: 'missing', media_ids: [] })),
  summary: { ready: 0, missing: 2, downloading: 0, upcoming: 0, unknown: 0, total: 2, specials_ready: 0, seasons: 1, complete: true } };
const answer = (n, packs) => ({ title: { id: ID, kind: 'series', title: TITLE.title }, target: { season: 3, episode: n, label: `S03E0${n}` },
  choices: [], packs, errors: [], complete: true, settled: true, sources: 1, confident: false, local: null,
  excluded: {}, queries: [], examples: {}, matched: 0, seen: 1 });
const seriesPack = (size) => ({ recommended: false, alternates: [], label: 'Full HD 1080p', release: { title: 'Mr.Halfway.S01-S03.1080p',
  kind: 'series', seasons: [1, 2, 3], episodes: [], provider: 'catalog_index', torrent_url: 'tok', availability: { level: 'good', label: 'Widely available' },
  confidence: { reason: 'x' }, compat: { level: 'browser', label: 'Plays here', reason: 'x' }, size_bytes: size, quality: { resolution: 1080 } } });

// The sheet with S3 E2's chooser open; `check(shown, b)` runs on what it shows, and the browser always closes.
async function chooser(size, check) {
  const b = await launch({ answers: {
    [`/api/entertainment/title/series/${ID}`]: TITLE,
    [`/api/entertainment/availability/series/${ID}`]: AVAIL,
    [`/api/entertainment/releases/series/${ID}`]: (req) => answer(+new URLSearchParams(req.query).get('episode'), [seriesPack(size)]),
  } });
  try {
    await b.open(`#/title/series/${ID}`);
    // As the user team did: Get & play on S3 E2 finds only the pack, and the row then offers Choose a version.
    await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="3:2"] [data-row=get]'), { what: 'S3 E2’s Get & play' });
    await b.evaluate(() => document.querySelector('[data-ep="3:2"] [data-row=get]').click());
    await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="3:2"] [data-row=choose]'), { what: 'S3 E2’s Choose a version' });
    await b.evaluate(() => document.querySelector('[data-ep="3:2"] [data-row=choose]').click());
    await b.waitFor(() => document.querySelector('.pack-group h4'), { what: 'the packs' });
    const shown = await b.evaluate(() => ({
      heading: document.querySelector('.pack-group h4').textContent,
      line: document.querySelector('.pack-group p').textContent,
      empty: document.querySelector('.empty.empty-inline p')?.textContent ?? null,
      meta: document.querySelector('.pack-group .choice-meta').textContent,
      tags: document.querySelector('.pack-group .choice-tags').textContent,
    }));
    await check(shown, b);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
}

test('P2. Mr Halfway S3 E2, only a seasons 1–3 pack: the sheet says so, and no size it doesn’t know', { skip }, async () => {
  await chooser(null, (shown) => {
    assert.equal(shown.heading, 'Seasons 1–3');
    assert.equal(shown.empty, 'Your sources only have Mr Halfway S3 E2 in a download of seasons 1–3. It’s listed below.');
    assert.match(shown.line, /every episode of seasons 1–3/);
    assert.equal(shown.tags, 'Seasons 1–3');
    assert.equal(shown.meta, 'Widely available', 'no size invented');
  });
});

test('P2. the pack’s size on its card when the source reports it', { skip }, async () => {
  await chooser(24.6e9, (shown) => assert.match(shown.meta, /^Widely available · 2\d(\.\d)? GB$/));
});
