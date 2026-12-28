// Day 27, slow catalog team (docs/GET-AND-PLAY.md "Day 27: the sheet never waits on a slow catalog"; user team F2, F3).
// F2: with the catalog 25 s late, a search result's sheet said "No synopsis is available for this title." for 22 s:
// a search preview has no synopsis, and the sheet drew it as if the full details had none. F3: Settings said "Getting
// your list ready…" while ready-ahead added nothing for want of free space; it now shows the server's own sentence.
// The whole real web app in headless Chrome (tests/sheet_browser.js), every API answer canned here.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d27_slow_catalog.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0369339';
const PREVIEW = { id: ID, kind: 'movie', title: 'Collateral', year: '2004', description: '', poster: null, backdrop: null,
  rating: '', runtime: '', genres: [], cast: [], directors: [], trailer: null, country: '', popularity: 5, adult: false,
  episodes: [], disambiguator: null, match: 'exact' };
const FULL = { ...PREVIEW, description: 'A cab driver becomes the hostage of a contract killer. He has one night to get free.',
  genres: ['Crime'], directors: ['Michael Mann'] };
const CARD = '#search-results .search-group .card:not(.is-skeleton)';

test('F2: while the full details load, the sheet says nothing of a synopsis, then shows it', { skip }, async () => {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const b = await launch({ answers: {
    '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [PREVIEW] : [], has_more: false,
      total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
    [`/api/entertainment/title/movie/${ID}`]: async () => { await held; return FULL; },
    [`/api/entertainment/availability/movie/${ID}`]: { local: [], downloads: [], downloads_error: null, indexing: false,
      checked_at: 0 },
  } });
  try {
    await b.open('#/search?q=collateral');
    await b.waitFor(() => !!document.querySelector('#search-results .search-group .card:not(.is-skeleton)'), { what: 'the result' });
    await b.click(CARD);
    // Get & play is offered while the catalog's details are still out (the library answered).
    await b.waitFor(() => !!document.querySelector('#title-dialog[open] .primary-slot button'), { what: 'Get & play' });
    const pending = await b.evaluate(() => document.querySelector('#title-dialog[open] .title-main')?.textContent ?? '');
    assert.doesNotMatch(pending, /No synopsis/, 'before day 27: “No synopsis is available for this title.” while it loaded');
    release();
    await b.waitFor(() => /one night/.test(document.querySelector('#title-dialog[open]')?.textContent ?? ''),
      { what: 'the synopsis, once the details are in' });
    assert.doesNotMatch(await b.evaluate(() => document.querySelector('#title-dialog[open]').textContent), /No synopsis/);
    assert.deepEqual(await b.errors(), []);
  } finally {
    release();
    await b.close();
  }
});

// Bugfinder #266 (fewer words): full details without a synopsis show no synopsis line at all; before, the sheet said
// "No synopsis is available for this title.".
test('F2: a title whose full details have no synopsis shows no line for it', { skip }, async () => {
  const b = await launch({ answers: {
    '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [PREVIEW] : [], has_more: false,
      total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
    [`/api/entertainment/title/movie/${ID}`]: { ...FULL, description: '' },
    [`/api/entertainment/availability/movie/${ID}`]: { local: [], downloads: [], downloads_error: null, indexing: false,
      checked_at: 0 },
  } });
  try {
    await b.open('#/search?q=collateral');
    await b.waitFor(() => !!document.querySelector('#search-results .search-group .card:not(.is-skeleton)'), { what: 'the result' });
    await b.click(CARD);
    // The director comes only with the full details: once it shows, the sheet drew them.
    await b.waitFor(() => /Michael Mann/.test(document.querySelector('#title-dialog[open]')?.textContent ?? ''),
      { what: 'the full details' });
    const sheet = await b.evaluate(() => ({ text: document.querySelector('#title-dialog[open]').textContent,
      line: !!document.querySelector('#title-dialog[open] .title-main .synopsis') }));
    assert.doesNotMatch(sheet.text, /No synopsis/, 'before #266: “No synopsis is available for this title.”');
    assert.equal(sheet.line, false);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('F3: Settings shows the server’s sentence for ready-ahead, a pause for free space included', { skip }, async () => {
  const paused = 'Paused: your library needs about 21 GB free to get openings ready.';
  const b = await launch({ answers: { '/api/ready-ahead': { enabled: true, titles: [], note: paused } } });
  try {
    await b.open('#/settings');
    await b.waitFor(() => !!document.querySelector('#ready-ahead-toggle'), { what: 'the ready-ahead switch' });
    await b.waitFor((want) => [...document.querySelectorAll('p[role=status]')].some((p) => p.textContent === want),
      { what: 'the pause sentence (before day 27: “Getting your list ready…”)' }, paused);
    assert.equal(await b.evaluate(() => /Getting your list ready/.test(document.body.textContent)), false);
  } finally {
    await b.close();
  }
});

// Review (m3): details that failed to load aren't details without a synopsis. The toast says they are unavailable;
// the sheet says nothing of a synopsis. Bugfinder #266: nor does a 404 (the catalog has no such title); before, it said
// "No synopsis is available".
for (const status of [502, 404]) {
  test(`m3: a title whose details answer ${status} says nothing of a synopsis`, { skip }, async () => {
    const b = await launch({ answers: {
      '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [PREVIEW] : [], has_more: false,
        total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
      '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
      [`/api/entertainment/title/movie/${ID}`]: reply(status, { detail: 'Static’s catalog has no details for this title yet.' }),
      [`/api/entertainment/availability/movie/${ID}`]: { local: [], downloads: [], downloads_error: null, indexing: false,
        checked_at: 0 },
    } });
    try {
      await b.open('#/search?q=collateral');
      await b.waitFor(() => !!document.querySelector('#search-results .search-group .card:not(.is-skeleton)'), { what: 'the result' });
      await b.click(CARD);
      await b.waitFor(() => /details|catalog/i.test(document.querySelector('#toasts')?.textContent ?? ''), { what: 'the toast' });
      await b.waitFor(() => !!document.querySelector('#title-dialog[open] .primary-slot button'), { what: 'Get & play' });
      const main = await b.evaluate(() => document.querySelector('#title-dialog[open] .title-main')?.textContent ?? '');
      assert.doesNotMatch(main, /No synopsis/, 'before the review (502) and #266 (404): “No synopsis is available”');
    } finally {
      await b.close();
    }
  });
}

// Review 2 (M-A): a release answer judged without the catalog's title (`provisional`) isn't kept by the tab. It kept
// every complete answer 5 minutes, so the sheet opened again a minute after the catalog answered (the server had
// dropped its copy) still led with the copy the stripped title had picked. Review 3: Play's early take waits for an
// answer that isn't provisional, as the TV's does (`play_now`). Both run app.js's own releaseChoices, keepReleases,
// playCandidates and startCost in a vm with a canned `api` (round 3: the browser version waited a fixed 300 ms).
const vm = require('node:vm');
const source = require('node:fs').readFileSync(require('node:path').join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const fn = (head) => {
  const start = source.indexOf(`\n${head}`);
  assert.ok(start >= 0, `app.js has ${head}`);
  return source.slice(start + 1, source.indexOf('\n}\n', start) + 2);
};
const line = (re) => source.match(re)[0];
function releases(answers, clock = {}) {
  const asked = [];
  const ctx = vm.createContext({ Date, Promise, setTimeout, Set, Map, Infinity, ...clock,
    releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    api: async (path) => { asked.push(path); return answers[Math.min(asked.length, answers.length) - 1]; } });
  vm.runInContext([line(/const responses = new Map\(\);/), line(/const PLAY_LOOK_MS = \d+;/),
    line(/const PLAY_LOOK_STEP = [\d.]+;/), fn('function startCost('), line(/const quickCopy = .*;/), fn('function playCandidates('),
    fn('function keepReleases('), fn('async function releaseChoices(')].join('\n') +
    '\nthis.releaseChoices = releaseChoices;', ctx);
  return { asked, choose: (opts) => ctx.releaseChoices({ kind: 'movie', id: 'tt1' }, null, opts) };
}
const copy = (title) => ({ title, provider: 'catalog_local_index', torrent_url: `tok-${title}`, availability: { level: 'good' },
  compat: { level: 'direct' }, quality: { resolution: 1080 }, size_bytes: 2 ** 31, confidence: { year_differs: false } });
const found = (title, more) => ({ errors: [], packs: [], choices: [{ recommended: true, release: copy(title), alternates: [] }], ...more });

for (const provisional of [true, false]) {
  test(`M-A: a complete ${provisional ? 'provisional' : 'full'} answer is ${provisional ? 'asked again' : 'kept'} by the tab`, async () => {
    const r = releases([found('English', { complete: true, provisional })]);
    await r.choose();
    await r.choose();
    // Before review 2: the second look was the tab's 5-minute copy, provisional or not.
    assert.equal(r.asked.length, provisional ? 2 : 1, r.asked.join(' | '));
  });
}

test('review 3: Play waits past a well-shared provisional copy for the answer with the catalog’s title', async () => {
  const r = releases([found('English', { complete: false, provisional: true }), found('French', { complete: true, provisional: false })]);
  const data = await r.choose({ eager: true });
  // Before: the provisional answer's quick-starting copy was taken at once (only the TV waited, through play_now).
  assert.equal(data.choices[0].release.title, 'French');
  assert.equal(r.asked.length, 2);
  const now = releases([found('English', { complete: false, provisional: false })]);
  assert.equal((await now.choose({ eager: true })).choices[0].release.title, 'English', 'a full answer is still taken at once');
  assert.equal(now.asked.length, 1);
});

test('Play consumes an early answer at once but paces empty, provisional and slow results', async () => {
  for (const wait of [0.5, 4]) {
    for (const kind of ['ready', 'empty', 'provisional', 'heavy']) {
      let now = 0;
      const clock = { Date: { now: () => now }, setTimeout: (fn, ms) => { now += ms; fn(); } };
      const first = { choices: [], complete: false };
      const early = found('Local', { complete: false, settled: true, provisional: kind === 'provisional' });
      if (kind === 'empty') early.choices = [];
      if (kind === 'heavy') early.choices[0].release.quality.resolution = 2160;
      const answers = [first, early, found('Final', {complete: true})];
      const r = releases(answers, clock);
      Object.defineProperty(answers, 1, {get() { now += 80; return early; }});
      const data = await r.choose({ eager: wait === 0.5 });
      const ready = kind === 'ready';
      assert.equal(data.choices[0].release.title, ready ? 'Local' : 'Final');
      assert.equal(r.asked.length, ready ? 2 : 3);
      assert.ok(r.asked[1].endsWith('&wait=' + wait + '&play=true&early=' + (wait === 0.5)));
      if (!ready) assert.ok(r.asked[2].endsWith('&early=false'));
      assert.equal(now, ready ? 80 : wait * 1000, kind);
    }
  }
});
