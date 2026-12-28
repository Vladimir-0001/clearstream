// Bugfinder #322 (docs/DOWNLOADS.md "Day 51: Play in the row"): a download still coming whose opening is here shows
// Play in its Downloads row, as the title sheet's row does, and its name opens the title's page. Run: node --test
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const DL = fs.readFileSync('app/static/downloads.js', 'utf8');
const cut = (text, from, to) => {
  const at = text.indexOf(from), end = text.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`no ${from} … ${to}`);
  return text.slice(at, end);
};
const { makeDocument } = require('./downloads_dom.js');

function setup({ bad = [] } = {}) {
  const dom = makeDocument();
  const calls = [];
  const context = vm.createContext({
    state: { admin: false, username: 'ana', advanced: false, bad: new Set(bad) }, Date, document: dom.doc,
    h: dom.h, $: dom.$, $$: dom.$$,
    api: async (url, opts) => { calls.push(['api', url, opts?.method ?? 'GET']); return { media: { id: 11 } }; },
    openPlayer: (media) => calls.push(['player', media.media.id]),
    openTitle: (page) => calls.push(['title', page.id]),
    pressing: (_btn, fn) => fn(), toast: (m) => calls.push(['toast', m]),
  });
  context.icon = name => dom.h('svg', { class: `icon-${name}` });
  vm.runInContext(cut(source, 'function fmtBytes(', 'function hueFor('), context);
  vm.runInContext(cut(DL, 'const STATE_LABEL = {', '// Day 21 (PT-71'), context);
  vm.runInContext(cut(DL, '// Rows are keyed by hash and updated in place', 'async function togglePause(')
    + cut(source, '// Writes only what changed', '// Day 30: the administrator'), context);
  const row = () => context.buildTorrentRow('a'.repeat(40));
  return { context, row, dom, calls };
}
const coming = extra => ({
  hash: 'a'.repeat(40), name: 'Sita.Sings.the.Blues.2008.1080p', title: 'Sita Sings the Blues (2008)',
  state: 'downloading', progress: 0.84, size: 3e9, dlspeed: 1e6, eta: 600, ratio: 0, num_seeds: 3, num_leechs: 1,
  paused: false, added_by: 'you', can_manage: true, media_id: null, files: 0, ready_id: 11,
  page: { kind: 'movie', id: 'tt1172203', title: 'Sita Sings the Blues', year: '2008', poster: null }, ...extra,
});
const flush = () => new Promise(r => setImmediate(r));

test('a row still coming whose opening is here shows Play, and Play opens that file', async () => {
  const { context, row, dom, calls } = setup();
  const r = row();
  context.updateTorrentRow(r, coming());
  const play = dom.$('[data-act=play]', r);
  assert.equal(play.hidden, false, 'before: only Pause and Delete');
  assert.equal(dom.$('.torrent-actions', r).hidden, false);
  play.dispatch('click');
  await flush();
  assert.deepEqual(calls, [['api', '/api/media/11', 'GET'], ['player', 11]]);
});

test('a paused row resumes before it plays, as the sheet\'s Play does', async () => {
  const { context, row, dom, calls } = setup();
  const r = row();
  context.updateTorrentRow(r, coming({ paused: true, state: 'pausedDL' }));
  dom.$('[data-act=play]', r).dispatch('click');
  await flush();
  assert.deepEqual(calls.map(c => c.slice(0, 2)), [['api', `/api/torrents/${'a'.repeat(40)}/resume`], ['api', '/api/media/11'], ['player', 11]]);
});

test('no Play without the server\'s readiness, nor for a copy that would not play here', () => {
  for (const [why, extra, bad] of [['not ready', { ready_id: null }, []], ['the copy that could not play', {}, [11]]]) {
    const { context, row, dom } = setup({ bad });
    const r = row();
    context.updateTorrentRow(r, coming(extra));
    assert.equal(dom.$('[data-act=play]', r).hidden, true, why);
  }
});

test('the name opens the title\'s page; a name with no known title stays plain text', () => {
  const { context, row, dom, calls } = setup();
  const r = row();
  context.updateTorrentRow(r, coming());
  const link = dom.$('[data-act=page]', r);
  assert.ok(link, 'before: the name was plain text');
  assert.equal(link.textContent, 'Sita Sings the Blues (2008)');
  link.dispatch('click');
  assert.deepEqual(calls, [['title', 'tt1172203']]);
  context.updateTorrentRow(r, coming({ page: null }));
  assert.equal(dom.$('[data-act=page]', r), null);
  assert.equal(dom.$('.torrent-name', r).textContent, 'Sita Sings the Blues (2008)');
});
