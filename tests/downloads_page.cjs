// The Downloads page rows and the shared time-left wording (live audit 2026-11-17). Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));

const { makeDocument } = require('./downloads_dom.js');
// The visible text of a node: hidden slots keep stale text, which nobody sees.
const text = node => node === null || node === undefined ? String(node) : typeof node === 'string' ? node
  : node.hidden ? '' : node.nodes.map(text).join('');

function setup({ admin = false, username = 'ana' } = {}) {
  const dom = makeDocument();
  const context = vm.createContext({ state: { admin, username }, Date, document: dom.doc, h: dom.h, $: dom.$, $$: dom.$$ });
  context.icon = name => dom.h('svg', { class: `icon-${name}` });
  vm.runInContext(between('function fmtBytes(', 'function hueFor('), context);
  vm.runInContext(between('const STATE_LABEL = {', 'async function loadDownloads('), context);
  vm.runInContext(between('// Rows are keyed by hash and updated in place', 'function playDownload('), context);
  vm.runInContext(`${between('const startedReleases = new Map();', 'function progressStrip(')}\nglobalThis.startedReleases = startedReleases;`, context);
  // The real row (buildTorrentRow), read through the old test's selector map.
  const row = () => {
    const el = context.buildTorrentRow('a'.repeat(40));
    el.parts = new Proxy({}, { get: (_, sel) => dom.$(sel, el) });
    return el;
  };
  return { context, row, dom };
}
const torrent = extra => ({
  hash: 'a'.repeat(40), name: 'www.UIndex.org    -    Nosferatu 1922 1080p BluRay x264', title: 'Nosferatu (1922)',
  state: 'stalledUP', progress: 1, size: 3e9, dlspeed: 0, eta: null, ratio: 0.4, num_seeds: 3, num_leechs: 1,
  paused: false, added_by: 'ana', media_id: 7, files: 1, ...extra,
});

test('finished and paused rows never print "null"', () => {
  const { context, row } = setup();
  for (const t of [torrent(), torrent({ state: 'pausedDL', progress: 0.4, paused: true, added_by: null, media_id: null, files: 0 })]) {
    const r = row();
    context.updateTorrentRow(r, t);
    const meta = r.parts['.torrent-meta'].children;
    assert.ok(meta.every(c => c !== null && c !== undefined && c !== false), 'no empty slot reaches replaceChildren');
    assert.doesNotMatch(meta.map(text).join(' '), /\bnull\b|undefined/);
  }
});

test('a member sees the title, Play, and nothing about seeding', () => {
  const { context, row } = setup();
  const r = row();
  context.updateTorrentRow(r, torrent());
  assert.equal(r.parts['.torrent-name'].textContent, 'Nosferatu (1922)');
  assert.equal(r.parts['.torrent-release'].hidden, true, 'the release name is an admin detail');
  assert.equal(r.parts['[data-act=play]'].hidden, false);
  assert.equal(r.dataset.media, 7);
  assert.equal(r.parts['[data-act=toggle]'].hidden, true, 'no seeding toggle for members');
  const meta = r.parts['.torrent-meta'].children.map(text).join(' ');
  assert.match(meta, /In your library/);
  assert.doesNotMatch(meta, /seed|peer|ratio/i);
});

test('the admin gets the release name, swarm numbers and seeding in the "⋯" menu', () => {
  const { context, row, dom } = setup({ admin: true, username: 'admin' });
  const r = row();
  context.updateTorrentRow(r, torrent({ can_manage: true })); // the server's may_manage: true for the admin
  assert.equal(r.parts['.torrent-release'].hidden, false);
  assert.match(r.parts['.torrent-release'].textContent, /UIndex/);
  const meta = r.parts['.torrent-meta'].children.map(text).join(' ');
  assert.match(meta, /Seeding \(idle\) · 3 seeds · 1 peers · ratio 0\.4/);
  // Round-2 audit: a "Resume seeding" text button crushed phone titles. It is a menu item behind "⋯" now.
  assert.equal(r.parts['[data-act=toggle]'].hidden, true);
  const more = r.parts['[data-act=more]'];
  assert.equal(more.hidden, false);
  assert.equal(more.attrs['aria-label'], 'More for Nosferatu (1922)');
  assert.equal(r.parts['.torrent-menu'].hidden, true);
  dom.doc.body.append(r);
  more.dispatch('click');
  assert.equal(r.parts['.torrent-menu'].hidden, false);
  assert.equal(more.attrs['aria-expanded'], 'true');
  assert.equal(dom.doc.activeElement, r.parts['[data-act=seed]'], 'the menu takes focus');
  assert.equal(r.parts['[data-act=seed]'].textContent, 'Stop seeding');
  r.parts['[data-act=seed]'].dispatch('keydown', { key: 'Escape' });
  assert.equal(r.parts['.torrent-menu'].hidden, true);
  assert.equal(dom.doc.activeElement, more, 'Escape returns focus to "⋯"');
  // A finished row that isn't seeding says so, without swarm numbers.
  context.updateTorrentRow(r, torrent({ can_manage: true, state: 'pausedUP', paused: true }));
  assert.equal(text(r.parts['.torrent-stats']), 'Not seeding');
  assert.equal(r.parts['[data-act=seed]'].textContent, 'Resume seeding');
});

test('a download nobody shares says so and offers another version or removal; "0% of 0 B" never shows', () => {
  const { context, row } = setup();
  const r = row();
  // Day 26: the chip's words come with the row (torrents.py STUCK_LABEL), as the server sends them.
  context.updateTorrentRow(r, torrent({ state: 'metaDL', progress: 0, size: 0, media_id: null, files: 0, can_manage: true, added_by: 'you', stuck: true, label: 'Not available' }));
  const meta = r.parts['.torrent-meta'].children.map(text).join(' ');
  assert.doesNotMatch(meta, /0 B|0%/);
  assert.match(meta, /Not available/);
  assert.match(meta, /Added by you/);
  assert.equal(r.parts['.torrent-stuck'].hidden, false);
  assert.match(r.parts['.torrent-stuck'].textContent, /No one is sharing this copy right now/);
  assert.equal(r.parts['[data-act=another]'].href, '#/search?q=Nosferatu');
  assert.equal(r.parts['[data-act=remove]'].hidden, false);
  context.updateTorrentRow(r, torrent({ state: 'metaDL', progress: 0, size: 0, media_id: null, files: 0, stuck: false }));
  assert.equal(r.parts['.torrent-stuck'].hidden, true);
  assert.match(text(r.parts['.status-chip']), /Getting file details/);
});

test('a pack opens in the Library; a row someone else added offers no controls to a member', () => {
  const { context, row } = setup();
  const r = row();
  context.updateTorrentRow(r, torrent({ title: 'Larkspur · Season 1', media_id: null, files: 8, added_by: 'ben' }));
  assert.equal(r.parts['[data-act=play]'].hidden, true);
  assert.equal(r.parts['[data-act=library]'].hidden, false);
  assert.equal(r.parts['[data-act=library]'].href, '#/library?q=Larkspur%20%C2%B7%20Season%201');
  assert.equal(r.parts['[data-act=delete]'].hidden, true);
  assert.equal(r.parts['[data-act=toggle]'].hidden, true);
});

test('a stalled download says it is waiting, on both pages, with one wording', () => {
  const { context } = setup();
  // Seen live: qBittorrent kept an old estimate, so a stalled download read "44m left".
  assert.equal(context.timeLeft({ state: 'stalledDL', progress: 0.3, dlspeed: 0, eta: 2640 }), 'Waiting for sources');
  assert.equal(context.timeLeft({ phase: 'stalled', progress: 0.3, dlspeed: 0, eta: 2640 }), 'Waiting for sources');
  assert.equal(context.timeLeft({ state: 'downloading', progress: 0.3, dlspeed: 0, eta: 8640000 }), 'Waiting for sources');
  // The Downloads row (qBittorrent fields) and the title sheet (phase) read the same estimate the same way.
  assert.equal(context.timeLeft({ state: 'downloading', progress: 0.3, dlspeed: 2e6, eta: 2640 }), 'about 44m left');
  assert.equal(context.timeLeft({ phase: 'downloading', progress: 0.3, dlspeed: 2e6, eta: 2640 }), 'about 44m left');
  assert.equal(context.timeLeft({ state: 'queuedDL', progress: 0, dlspeed: 0, eta: 0 }), null);
  assert.equal(context.timeLeft({ state: 'pausedDL', paused: true, progress: 0.3, dlspeed: 0, eta: 0 }), null);
  const { context: ctx, row } = setup();
  const r = row();
  ctx.updateTorrentRow(r, torrent({ state: 'stalledDL', progress: 0.3, eta: 2640, media_id: null, files: 0 }));
  const meta = r.parts['.torrent-meta'].children.map(text).join(' ');
  assert.match(meta, /Waiting for sources/);
  assert.doesNotMatch(meta, /left/);
});

test('a release already added reads "Downloading" instead of offering a duplicate', () => {
  const { context } = setup();
  const r = { title: 'Nosferatu.1922.1080p', torrent_url: 'tok-1', key: 'nosferatu 1922:2800' };
  assert.equal(context.releaseState(r, { downloads: [] }), null);
  context.startedReleases.set('tok-1', { hash: 'b'.repeat(40), at: Date.now() });
  assert.equal(context.releaseState(r, { downloads: [] }), 'Downloading'); // before the next status answer
  assert.equal(context.releaseState(r, { downloads: [{ hash: 'b'.repeat(40), phase: 'downloading' }] }), 'Downloading');
  assert.equal(context.releaseState(r, { downloads: [{ hash: 'b'.repeat(40), phase: 'ready' }] }), 'Downloaded');
  // Someone else's download of the same torrent (a magnet's key is its hash) counts too.
  const magnet = { title: 'Other listing', magnet_url: 'magnet:?xt=urn:btih:' + 'c'.repeat(40), key: 'c'.repeat(40) };
  assert.equal(context.releaseState(magnet, { downloads: [{ hash: 'c'.repeat(40), phase: 'stalled' }] }), 'Downloading');
});
