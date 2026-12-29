'use strict';
// #163 (docs/SEARCH-AS-THEY-ANSWER.md): the manual copy search shows rows as each source answers. In headless Chrome,
// on the Connections page, with the streamed answer fed a line at a time from the test (the harness hands a body over
// in one piece, so the page's fetch of /api/search/stream is answered by a stream the test writes to):
// - the first source's rows are on screen while another source is still being asked, under a quiet "still looking";
// - before the person touches the list, a later better copy goes to the top; after a touch it joins at the bottom with
//   a "New" mark and the rows already there stay where they were;
// - the line says when it's done; Stop and a new search close the request and the page keeps what it found;
// - a server without the streamed search answers once from /api/search, as before.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/search_as_they_answer_browser.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };
const CATALOGS = [{ id: 'jackett', name: 'Jackett', kind: 'torznab', enabled: true, health: { status: 'ok', checked_at: 1764720000 } },
  { id: 'local', name: 'Local index', local: true, enabled: true, health: { ok: true } }];
const ANSWERS = { '/api/auth/session': ADMIN, '/api/catalogs': CATALOGS, '/api/torrents': { torrents: [] },
  '/api/providers': [{ id: 'jackett', name: 'Jackett', enabled: true }, { id: 'local', name: 'Local index', enabled: true }] };
const SOURCES = [{ id: 'local', name: 'Local index' }, { id: 'jackett', name: 'Jackett' }];

const copy = (title, seeders, provider = 'local') => ({ id: `${provider}:${title}`, title, provider, provider_name: provider === 'local' ? 'Local index' : 'Jackett',
  size_bytes: 2 * 2 ** 30, seeders, magnet_url: `magnet:?xt=urn:btih:${title.replace(/\W/g, '').padEnd(40, '0').slice(0, 40)}` });

// The page's fetch of /api/search/stream answers with a stream this test writes to; every other request goes on as before.
function feedInPage() {
  const real = window.fetch;
  window.__streams = [];
  window.fetch = (url, opts = {}) => {
    if (!String(url).startsWith('/api/search/stream')) return real(url, opts);
    let ctl;
    const s = { url: String(url), aborted: false };
    const body = new ReadableStream({ start(c) { ctl = c; } });
    s.send = (e) => ctl.enqueue(new TextEncoder().encode(`${JSON.stringify(e)}\n`));
    s.end = () => ctl.close();
    opts.signal?.addEventListener('abort', () => {
      s.aborted = true;
      try { ctl.error(new DOMException('The user aborted a request.', 'AbortError')); } catch {}
    });
    window.__streams.push(s);
    return Promise.resolve(new Response(body, { headers: { 'content-type': 'application/x-ndjson' } }));
  };
}

async function start(b, q) {
  await b.open('#/connections');
  await b.waitFor(() => document.querySelector('#catalog-sources')?.getAttribute('aria-busy') === 'false', { what: 'the sources' });
  await b.evaluate(feedInPage);
  const n = await b.evaluate(() => window.__streams.length);
  await b.evaluate((text) => { document.querySelector('#source-q').value = text; document.querySelector('#source-search-form').requestSubmit(); }, q);
  await b.waitFor((k) => window.__streams.length > k, { what: 'the streamed search' }, n);
}
const send = (b, ...events) => b.evaluate((es) => es.forEach((e) => window.__streams.at(-1).send(e)), events);
const end = (b) => b.evaluate(() => window.__streams.at(-1).end());
const titles = (b) => b.evaluate(() => [...document.querySelectorAll('#source-results .release h4')].map((x) => x.textContent).join('|'));
// The line's words (Stop is a button beside them).
const line = (b) => b.evaluate(() => document.querySelector('#source-results .note-live > span:not(.spinner)')?.textContent ?? '');
const marked = (b) => b.evaluate(() => [...document.querySelectorAll('#source-results .release')]
  .filter((x) => x.querySelector('.release-new')).map((x) => x.querySelector('h4').textContent).join('|'));

test('rows show as each source answers; a late better copy tops an untouched list, then joins below with "New"', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await start(b, 'harbor');
    assert.match(await b.evaluate(() => window.__streams[0].url), /\/api\/search\/stream\?q=harbor&/);
    await send(b, { type: 'start', sources: SOURCES });
    await b.waitFor(() => document.querySelector('#source-results .note-live > span:not(.spinner)')?.textContent === 'Looking in 2 sources…', { what: 'the looking line' });
    // The local index answers; the other source is still being asked (the stream stays open).
    await send(b, { type: 'rows', provider: 'local', results: [copy('Copy B', 40), copy('Copy C', 20)] }, { type: 'answered', provider: 'local' });
    await b.waitFor(() => document.querySelectorAll('#source-results .release').length === 2, { what: 'the first rows' });
    assert.equal(await titles(b), 'Copy B|Copy C');
    assert.match(await line(b), /2 versions so far · still looking in 1 source…/);
    assert.equal(await b.evaluate(() => document.querySelectorAll('#source-results .row-skeleton').length), 0, 'the placeholders made way');
    assert.equal(await b.evaluate(() => !!document.querySelector('#source-results .note-live .note-stop')), true, 'Stop is offered');
    // Untouched: a better copy goes where its seeders put it, the top.
    await send(b, { type: 'rows', provider: 'jackett', results: [copy('Copy A', 90, 'jackett')] });
    await b.waitFor(() => document.querySelectorAll('#source-results .release').length === 3, { what: 'the third row' });
    assert.equal(await titles(b), 'Copy A|Copy B|Copy C');
    assert.equal(await marked(b), '', 'nothing is marked new before a touch');
    // The person presses on the list (not a button): what they see stays put from now on.
    // Compare the same viewport position after the page entrance has stopped moving the whole list.
    await b.waitFor(() => !document.getAnimations().some((a) => a.animationName === 'view-in' && a.playState === 'running'),
      { what: 'the search view to finish entering' });
    await b.evaluate(async () => { await document.fonts.ready; return true; });
    await b.click('#source-results .release h4'); // (the click scrolls it into view first)
    const before = await b.evaluate(() => { window.__top = document.querySelector('#source-results .release'); return Math.round(window.__top.getBoundingClientRect().top); });
    await send(b, { type: 'rows', provider: 'jackett', results: [copy('Copy Z', 500, 'jackett')] });
    await b.waitFor(() => document.querySelectorAll('#source-results .release').length === 4, { what: 'the late row' });
    assert.equal(await titles(b), 'Copy A|Copy B|Copy C|Copy Z', 'the late copy joins below');
    assert.equal(await marked(b), 'Copy Z');
    // Whole CSS pixels: the live line's words can shift layout by a fraction of a pixel; a re-sort moves a full row.
    assert.equal(await b.evaluate(() => document.querySelector('#source-results .release') === window.__top), true, 'the same row is still on top');
    assert.equal(await b.evaluate(() => Math.round(window.__top.getBoundingClientRect().top)), before, 'the top row did not move');
    await send(b, { type: 'note', message: '1 of 2 indexers didn’t answer in time; results from the others are shown.' },
      { type: 'answered', provider: 'jackett' }, { type: 'done', total: 4, has_more: false, page: 1, page_size: 24 });
    await end(b);
    await b.waitFor(() => document.querySelector('#source-results .note-live')?.textContent.startsWith('Done'), { what: 'the done line' });
    assert.equal(await line(b), 'Done · 4 versions from 2 sources');
    assert.equal(await b.evaluate(() => !!document.querySelector('#source-results .note-live .spinner, #source-results .note-live .note-stop')), false);
    assert.match(await b.evaluate(() => document.querySelector('#source-results .note-warn:not([hidden])')?.textContent ?? ''), /1 of 2 indexers didn’t answer in time/);
    assert.equal(await b.evaluate(() => document.querySelector('#source-results').getAttribute('aria-busy')), 'false');
    assert.equal(await b.evaluate(() => document.querySelector('#source-pager').hidden), true);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('Stop closes the request and keeps what was found; a new search closes the old one', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await start(b, 'harbor');
    await send(b, { type: 'start', sources: SOURCES }, { type: 'rows', provider: 'local', results: [copy('Copy B', 40)] }, { type: 'answered', provider: 'local' });
    await b.waitFor(() => document.querySelectorAll('#source-results .release').length === 1, { what: 'the first row' });
    await b.click('#source-results .note-live .note-stop');
    await b.waitFor(() => document.querySelector('#source-results .note-live')?.textContent.startsWith('Stopped'), { what: 'the stopped line' });
    assert.equal(await line(b), 'Stopped · showing the 1 version found so far');
    assert.equal(await b.evaluate(() => window.__streams[0].aborted), true, 'the request was closed');
    assert.equal(await titles(b), 'Copy B');
    // A row from the closed request never lands (the stream is gone; nothing more is read).
    assert.equal(await b.evaluate(() => document.querySelector('#source-results').getAttribute('aria-busy')), 'false');

    // A second search while the first is still open: the first is closed and its late rows never show.
    await b.evaluate(() => { document.querySelector('#source-q').value = 'meadow'; document.querySelector('#source-search-form').requestSubmit(); });
    await b.waitFor(() => window.__streams.length === 2, { what: 'the second search' });
    await send(b, { type: 'start', sources: SOURCES }, { type: 'rows', provider: 'local', results: [copy('Meadow 1', 10)] });
    await b.evaluate(() => { document.querySelector('#source-q').value = 'river'; document.querySelector('#source-search-form').requestSubmit(); });
    await b.waitFor(() => window.__streams.length === 3, { what: 'the third search' });
    assert.equal(await b.evaluate(() => window.__streams[1].aborted), true, 'the old search was closed');
    await send(b, { type: 'start', sources: SOURCES }, { type: 'rows', provider: 'local', results: [copy('River 1', 10)] },
      { type: 'answered', provider: 'local' }, { type: 'answered', provider: 'jackett' }, { type: 'done', total: 1, has_more: false, page: 1, page_size: 24 });
    await end(b);
    await b.waitFor(() => document.querySelector('#source-results .note-live')?.textContent.startsWith('Done'), { what: 'the done line' });
    assert.equal(await titles(b), 'River 1');
    assert.equal(await b.evaluate(() => document.querySelectorAll('#source-results .note-live').length), 1, 'one line, the new search\'s');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('nothing found: the empty state, once every source answered', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await start(b, 'harbor');
    await send(b, { type: 'start', sources: SOURCES }, { type: 'answered', provider: 'local' }, { type: 'answered', provider: 'jackett' },
      { type: 'done', total: 0, has_more: false, page: 1, page_size: 24 });
    await end(b);
    const shown = await b.waitFor(() => document.querySelector('#source-results')?.getAttribute('aria-busy') === 'false' && document.querySelector('#source-results').innerText, { what: 'the end' });
    assert.match(shown, /No releases found/);
    assert.equal(await b.evaluate(() => document.querySelectorAll('#source-results .row-skeleton, #source-results .note-live').length), 0);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a server without the streamed search: one answer from /api/search, as before', { skip }, async () => {
  const b = await launch({ answers: { ...ANSWERS,
    '/api/search': () => ({ results: [copy('Copy B', 40), copy('Copy A', 90)], has_more: false, more: false, total: 2, errors: [] }) } });
  try {
    await b.open('#/connections');
    await b.waitFor(() => document.querySelector('#catalog-sources')?.getAttribute('aria-busy') === 'false', { what: 'the sources' });
    await b.evaluate(() => { document.querySelector('#source-q').value = 'harbor'; document.querySelector('#source-search-form').requestSubmit(); });
    await b.waitFor(() => document.querySelectorAll('#source-results .release').length === 2, { what: 'the one-answer rows' });
    assert.deepEqual(b.requests.filter((r) => /^\/api\/search/.test(r.path)).map((r) => r.path), ['/api/search/stream', '/api/search']);
    assert.equal(await b.evaluate(() => document.querySelectorAll('#source-results .note-live').length), 0);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
