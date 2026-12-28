// #298 (bugfinder, real-iPhone walk): the season list says where the person is. A started episode shows the time
// left with its bar, not "Ready", and a leading run of watched or not-downloaded episodes folds into one quiet row,
// so the season opens at the episode in progress or the next ready one. Render tests on the real sheet.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const id = 'tt0000298';
const episodes = Array.from({ length: 14 }, (_, i) => ({ episode: i + 1, season: 1, title: 'Chapter ' + (i + 1),
  overview: 'A quiet fixture episode for the season list.', released: '2020-03-01' }));
const show = { id, title: 'Fixture Show', kind: 'series', year: '2020', genres: ['Drama'], episodes };
// position by episode: the files here (duration 1500 s); every other episode is not downloaded. `played`: played_at
// by episode, for where the viewer is (Play's episode).
const answersFor = (pos, played = {}) => {
  const local = Object.entries(pos).map(([ep, position]) => ({
    media: { id: 900 + Number(ep), title: 'Chapter ' + ep, kind: 'video', rel_path: 'e' + ep + '.mp4', size: 1e8, mtime: 1,
      browser_playable: true },
    position, duration: 1500, season: 1, episodes: [Number(ep)], ...(played[ep] ? { played_at: played[ep] } : {}) }));
  const here = Object.keys(pos).length;
  const answers = {
    ['/api/entertainment/title/series/' + id]: show,
    ['/api/entertainment/availability/series/' + id]: { partial: false, local, downloads: [], downloads_error: null,
      episodes: episodes.map((ep) => ({ ...ep, status: pos[ep.episode] !== undefined ? 'ready' : 'missing', media_ids: [] })),
      summary: { seasons: 1, ready: here, downloading: 0, upcoming: 0, missing: 14 - here, unknown: 0, total: 14 } },
  };
  for (const f of local) answers['/api/media/' + f.media.id + '/thumbnail'] =
    text('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="#456"/></svg>', 'image/svg+xml');
  return answers;
};
const look = () => ({
  fold: document.querySelector('.episode-fold')?.innerText.replace(/\s+/g, ' ').trim() ?? null,
  expanded: document.querySelector('.episode-fold button')?.getAttribute('aria-expanded') ?? null,
  rows: [...document.querySelectorAll('#title-dialog .episode-list > li[data-ep]')].map(li => li.dataset.ep),
  states: Object.fromEntries([...document.querySelectorAll('#title-dialog [data-ep]')].map(li =>
    [li.dataset.ep, li.querySelector('.episode-state')?.textContent ?? null])),
  bars: [...document.querySelectorAll('#title-dialog .episode-point')].map(bar => bar.closest('[data-ep]').dataset.ep),
  wide: document.documentElement.scrollWidth > innerWidth,
});
const open = async (pos, width, played) => {
  const b = await launch({ answers: answersFor(pos, played), viewport: { width, height: 932 }, mobile: width < 768 });
  await b.open('#/title/series/' + id);
  // E12 is a file here in every fixture: its "Ready" means the availability answer is drawn (before it, the rows say
  // "checking" and nothing folds yet).
  await b.waitFor(() => document.querySelector('#title-dialog[open] .episode-list > li[data-ep="1:12"] .episode-state')?.textContent === 'Ready');
  return b;
};

for (const width of [430, 1440]) {
  // Ten minutes in, so E10 is also Play's episode ("Resume S1 E10"). A minute's peek isn't where the viewer is: Play
  // names E1 then, and the run stays open (round 1 of #1172).
  test('ten minutes into E10 after nine not downloaded: the season opens at E10, its time left shown, at ' + width,
    { skip: !chrome() }, async () => {
      const b = await open({ 10: 600, 11: 0, 12: 0 }, width);
      try {
        const got = await b.evaluate(look);
        assert.equal(got.fold, 'S1 E1–E9 Not downloaded');
        assert.equal(got.expanded, 'false');
        assert.deepEqual(got.rows, ['1:10', '1:11', '1:12', '1:13', '1:14']);
        assert.equal(got.states['1:10'], '15 min left'); // was "Ready"
        assert.deepEqual(got.bars, ['1:10']);
        assert.equal(got.wide, false);
        // The tap opens the run, and the focus goes to its first episode.
        await b.evaluate(() => document.querySelector('.episode-fold button').click());
        await b.waitFor(() => !document.querySelector('.episode-fold'));
        const after = await b.evaluate(() => ({ rows: document.querySelectorAll('#title-dialog .episode-list > li[data-ep]').length,
          focus: document.activeElement.closest('[data-ep]')?.dataset.ep }));
        assert.deepEqual(after, { rows: 14, focus: '1:1' });
        assert.deepEqual(await b.errors(), []);
      } finally { await b.close(); }
    });
}

test('watched episodes fold too; a peek stays unmarked', { skip: !chrome() }, async () => {
  const b = await open({ 1: 1500, 2: 1490, 3: 1450, 4: 5, 12: 0 }, 430);
  try {
    const got = await b.evaluate(look);
    assert.equal(got.fold, 'S1 E1–E3 Watched');
    assert.equal(got.rows[0], '1:4');
    assert.equal(got.states['1:4'], 'Ready'); // 5 s is a peek: the player starts it over
    assert.deepEqual(got.bars, []);
  } finally { await b.close(); }
});

test('one row is not folded, and a list showing only ready episodes never folds', { skip: !chrome() }, async () => {
  const b = await open({ 2: 300, 12: 0 }, 430);
  try {
    let got = await b.evaluate(look);
    assert.equal(got.fold, null);
    assert.equal(got.rows[0], '1:1');
    assert.equal(got.states['1:2'], '20 min left');
    await b.close();
    const c = await open({ 10: 600, 11: 0, 12: 0 }, 430);
    try {
      await c.evaluate(() => {
        const filter = [...document.querySelectorAll('#title-dialog select')].find(s => [...s.options].some(o => o.value === 'ready'));
        filter.value = 'ready';
        filter.dispatchEvent(new Event('change'));
      });
      await c.waitFor(() => document.querySelectorAll('#title-dialog .episode-list > li[data-ep]').length === 3);
      got = await c.evaluate(look);
      assert.equal(got.fold, null);
    } finally { await c.close(); }
  } finally { await b.close().catch(() => {}); }
});

// Round 1 of #1172 (the desk): E4 is Play's next ("Get & play S1 E4") but not downloaded, so the run went on through it
// and the list opened at E5, past the episode Play names. The run stops at Play's episode.
test('the fold stops at the episode Play names', { skip: !chrome() }, async () => {
  const b = await open({ 1: 1500, 2: 1500, 3: 1500, 5: 0, 6: 0, 12: 0 }, 430, { 1: 1600000001, 2: 1600000002, 3: 1700000000 });
  try {
    const got = await b.evaluate(look);
    assert.equal(got.fold, 'S1 E1–E3 Watched');
    assert.equal(got.rows[0], '1:4');
    assert.match(await b.evaluate(() => document.querySelector('#title-dialog .btn-primary').textContent), /S1 E4/);
  } finally { await b.close(); }
});

// Round 1 of #1172 (the desk): every redraw (the availability poll while something downloads, a late answer) dropped
// the focus on the folded run's button to <body>. It stays on the new button.
test('focus on the fold stays through a redraw', { skip: !chrome() }, async () => {
  const b = await open({ 10: 600, 11: 0, 12: 0 }, 430);
  try {
    const got = await b.evaluate(() => {
      document.querySelector('.episode-fold button').focus();
      const filter = [...document.querySelectorAll('#title-dialog select')].find(s => [...s.options].some(o => o.value === 'all'));
      filter.dispatchEvent(new Event('change')); // the same redraw (renderEpisodes) every update does
      return { fold: !!document.activeElement.closest('.episode-fold'), button: document.activeElement.tagName };
    });
    assert.deepEqual(got, { fold: true, button: 'BUTTON' });
  } finally { await b.close(); }
});
