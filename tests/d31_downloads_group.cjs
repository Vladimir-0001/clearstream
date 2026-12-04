'use strict';
// Round 13, item 4 (docs/DOWNLOADS.md "Round 13: one row per title"): one title showed as several Downloads rows (a
// film grabbed twice, a season's episodes one row each). Now one row with its name and count, opening onto each
// copy's own row, its progress and actions as before. The real web app in headless Chrome; the server's `group`.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_downloads_group.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const torrent = (hash, title, group, progress = 0.4) => ({
  hash: hash.repeat(40), name: title, title, group, state: progress < 1 ? 'downloading' : 'uploading', progress, size: 1e9,
  dlspeed: 2e6, eta: 600, ratio: 0, num_seeds: 3, num_leechs: 1, paused: false, added_by: 'you', can_manage: true,
  media_id: null, files: 0, added_on: 0,
});
let polls = 0;
const LIST = () => {
  polls += 1;
  return { transfer: { dl_info_speed: 0, up_info_speed: 0 }, removed: [], torrents: [
    torrent('a', 'Larkspur · S1 E1', 'Larkspur', 0.2 + polls / 100), torrent('b', 'Larkspur · S1 E2', 'Larkspur', 0.5), torrent('c', 'Larkspur · S1 E3', 'Larkspur', 0.7),
    torrent('d', 'The Matrix (1999)', 'The Matrix (1999)', 0.3), torrent('e', 'The Matrix (1999)', 'The Matrix (1999)', 0.6),
    torrent('f', 'Dune (2021)', 'Dune (2021)', 0.9),
  ] };
};

test('one row per title with its count; open, each copy keeps its own progress and actions; the poll keeps it open', { skip }, async () => {
  const b = await launch({ answers: { '/api/torrents': LIST } });
  try {
    await b.open('#/downloads');
    const rows = await b.waitFor(() => {
      const r = [...document.querySelectorAll('#torrent-list[aria-busy=false] > li:not(.torrent-section):not(.is-skeleton)')].map((li) => (li.matches('.torrent-group')
        ? `${li.querySelector('summary strong').textContent} x${li.querySelector('.torrent-group-count').textContent}`
        : li.dataset.name));
      return r.length === 3 && r;
    }, { what: 'three rows (before: six)' });
    assert.deepEqual(rows.slice(0, 2), ['Larkspur x3', 'The Matrix (1999) x2']);
    assert.match(rows[2], /Dune/, 'a title with one copy is its row as before');
    assert.equal(await b.evaluate(() => document.querySelector('.torrent-group summary').getAttribute('aria-label')), 'Larkspur, 3 downloads');
    await b.click('.torrent-group summary');
    const inside = await b.evaluate(() => [...document.querySelectorAll('.torrent-group')[0].querySelectorAll('.torrent[data-hash]')]
      .map((el) => ({ bar: !!el.querySelector('.progress, [role=progressbar], progress'), buttons: el.querySelectorAll('button').length })));
    assert.equal(inside.length, 3, 'its three copies');
    assert.ok(inside.every((r) => r.bar && r.buttons > 0), 'each with its own progress and actions');
    const before = polls;
    assert.equal(await b.evaluate(() => document.querySelector('.torrent-group details').open), true, 'opened');
    await new Promise((r) => setTimeout(r, 4000)); // a poll or more (every 3 s): the row stays open, nothing re-made
    assert.ok(polls > before, 'polled again');
    assert.equal(await b.evaluate(() => document.querySelector('.torrent-group details').open), true, 'the poll keeps it open');
  } finally {
    await b.close();
  }
});
