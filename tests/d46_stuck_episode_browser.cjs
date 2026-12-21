// A stuck Downloads row should never lose the requested episode. No outside requests.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

test('Downloads → Find another copy → confirm the exact episode, without starting anything', {skip: !chrome()}, async () => {
  const show = { id: 'tt0000001', kind: 'series', title: 'Sandbox Show' };
  const target = {season: 5, episode: 10};
  const episodes = [1, 10].map(episode => ({season: 5, episode, title: 'Part ' + episode, released: '2024-01-01T00:00:00Z'}));
  const row = {hash: 'b'.repeat(40), name: 'Sandbox.Show.S05E10', title: 'Sandbox Show · S5 E10',
    stuck: true, state: 'metaDL', label: 'Not available', size: 0, progress: 0, retry: {...show, ...target}};
  const lookup = '/api/entertainment/releases/series/' + show.id;
  const release = { title: 'Sandbox.Show.S05E10.1080p', provider: 'catalog_index', torrent_url: 'tok-alt',
    availability: {level: 'good', label: '14 sharing'}, compat: {level: 'good'}, tier_label: '1080p',
    confidence: {}, size_bytes: 1e9, quality: {resolution: 1080} };
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/torrents': {transfer: {dl_info_speed: 0, up_info_speed: 0}, torrents: [row]},
    ['/api/entertainment/title/series/' + show.id]: {...show, episodes},
    ['/api/entertainment/availability/series/' + show.id]: {local: [], downloads: [], indexing: false,
      episodes: episodes.map(e => ({...e, status: 'missing', media_ids: []})), version: 'v1',
      summary: {ready: 0, missing: 2, downloading: 0, upcoming: 0, unknown: 0, total: 2, complete: true}},
    [lookup]: req => ({title: show, target, complete: true, settled: true, sources: 1, errors: [], packs: [], excluded: {}, queries: [], local: null,
      choices: new URLSearchParams(req.query).get('episode') === '10'
        ? [{recommended: true, label: '1080p', alternates: [], release}] : []}),
  }});
  try {
    await b.open('#/downloads');
    await b.click('.torrent-stuck:not([hidden]) [data-act=another]');
    await b.waitFor(() => document.querySelector('.choice-row button:not(:disabled)'));
    assert.ok(b.requests.some(r => r.path === lookup && new URLSearchParams(r.query).get('season') === '5'
      && new URLSearchParams(r.query).get('episode') === '10'));
    await b.click('.choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'));
    assert.match(await b.evaluate(() => document.querySelector('#release-heading').textContent), /Sandbox Show.*S5 E10.*Part 10/);
    assert.equal(b.requests.some(r => r.method === 'POST' && r.path.startsWith('/api/torrents')), false);
    assert.deepEqual(await b.errors(), []);
  } catch (error) {
    console.log(await b.errors(), b.requests.map(r => r.path + r.query), await b.evaluate(() => [
      location.hash, document.querySelector('dialog[open]')?.id, document.body.innerText.slice(-1100)
    ]));
    throw error;
  } finally { await b.close(); }
});
