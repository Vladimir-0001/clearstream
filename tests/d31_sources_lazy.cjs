'use strict';
// Lean, day 31 (docs/FRONTEND-PERFORMANCE.md "Day 31: pay back and settle"): the administrator's Connections page moved
// as it was from app.js to app/static/sources.js, imported when the page opens. In headless Chrome: a start never asks
// for it; the page draws its sources with their health, the list/index switch, Remove's confirm, the source search and
// its pager, as before; the file picker (app.js) still names the chosen file.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_sources_lazy.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };
const CATALOGS = [{ id: 'jackett', name: 'Jackett', kind: 'torznab', enabled: true, health: { status: 'ok', checked_at: 1764720000 } },
  { id: 'local', name: 'Local index', local: true, enabled: true, health: { ok: true } }];

test('app.js no longer carries the page; a start never asks for sources.js', { skip }, async () => {
  const app = fs.readFileSync('app/static/app.js', 'utf8');
  assert.doesNotMatch(app, /async function showCatalogs\(|async function searchSources\(/, 'before: in every start');
  const b = await launch({ answers: { '/api/auth/session': ADMIN } });
  try {
    await b.open('#/home');
    await b.evaluate(() => new Promise((r) => setTimeout(r, 1200)));
    assert.ok(!b.requests.some((r) => /sources\.js/.test(r.path)));
  } finally {
    await b.close();
  }
});

test('the Connections page as before: its sources, the switch, Remove\'s confirm, the search and its pager', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ADMIN, '/api/catalogs': CATALOGS,
    '/api/providers': [{ id: 'jackett', name: 'Jackett', enabled: true }],
    '/api/search': (req) => ({ results: [], has_more: /page=1/.test(req.query), more: false, total: 0, errors: [] }) } });
  try {
    await b.open('#/connections');
    const drawn = await b.waitFor(() => {
      const root = document.querySelector('#catalog-sources');
      return root?.getAttribute('aria-busy') === 'false' && root.innerText.includes('Jackett') && root.innerText;
    }, { what: 'the sources' });
    assert.match(drawn, /Local index/);
    assert.equal(await b.evaluate(() => [...document.querySelectorAll('#filter-provider option')].map((o) => o.textContent).join('|')), 'All sources|Jackett');
    await b.evaluate(() => { const m = document.querySelector('#catalog-mode'); m.value = 'list'; m.dispatchEvent(new Event('change')); });
    assert.deepEqual(await b.evaluate(() => [document.querySelector('#index-fields').hidden, document.querySelector('#list-fields').hidden]), [true, false]);
    await b.evaluate(() => [...document.querySelectorAll('#catalog-sources button')].find((x) => x.textContent === 'Remove').click());
    assert.equal(await b.waitFor(() => document.querySelector('dialog[open] h2')?.textContent, { what: 'Remove\'s confirm' }), 'Remove Jackett?');
    await b.evaluate(() => document.querySelector('dialog[open]').close());
    await b.evaluate(() => { document.querySelector('#source-q').value = 'ubuntu'; document.querySelector('#source-search-form').requestSubmit(); });
    await b.waitFor(() => !document.querySelector('#source-pager').hidden, { what: 'the pager (more results)' });
    await b.evaluate(() => document.querySelector('#source-next').click());
    await b.waitFor((n) => document.querySelector('#source-page').textContent === n, { what: 'page 2' }, 'Page 2');
    const asked = b.requests.filter((r) => r.path === '/api/search').map((r) => new URLSearchParams(r.query).get('page'));
    assert.deepEqual(asked, ['1', '2']);
  } finally {
    await b.close();
  }
});

test('sources.js fails to load: Enter is no page load, and Try again loads it (the review of #395, S1/S2)', { skip }, async () => {
  const answers = { '/api/auth/session': ADMIN, '/api/catalogs': CATALOGS, '/api/providers': [{ id: 'jackett', name: 'Jackett', enabled: true }],
    '/static/sources.js': () => { delete answers['/static/sources.js']; return reply(503, { detail: 'Starting' }); } };
  const b = await launch({ answers });
  try {
    await b.open('#/connections');
    await b.waitFor(() => document.querySelector('#catalog-sources')?.innerText.includes('Couldn’t load connections'), { what: 'the card' });
    await b.evaluate(() => { window.stillHere = true; document.querySelector('#source-q').value = 'ubuntu'; document.querySelector('#source-search-form').requestSubmit(); });
    await b.evaluate(() => new Promise((r) => setTimeout(r, 1200)));
    assert.equal(await b.evaluate(() => window.stillHere === true && location.search), '', 'before: a native GET, the page reloaded');
    await b.evaluate(() => [...document.querySelectorAll('#catalog-sources button')].find((x) => x.textContent.includes('Try again')).click());
    await b.waitFor(() => document.querySelector('#catalog-sources')?.innerText.includes('Jackett'), { what: 'the sources, on Try again' });
  } finally {
    await b.close();
  }
});

test('a throw as the page starts shows the card, not a blank page (N6)', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ADMIN,
    '/static/sources.js': text('export default () => { throw new Error("It broke while starting."); };', 'text/javascript') } });
  try {
    await b.open('#/connections');
    const card = await b.waitFor(() => document.querySelector('#catalog-sources .empty.is-error')?.innerText, { what: 'the card' });
    // Day 37 (#513 follow-up 1): a throw as the page starts is a tab left open across an update; a reload mends it.
    assert.match(card, /Couldn’t load connections[\s\S]*Clearstream was updated while this page was open\. Try again reloads it\.[\s\S]*Try again/);
    assert.doesNotMatch(card, /It broke/, 'plain words, not the page\'s own error');
    // #518 review: and its Try again reloads the page (clicked after the evaluate returns: a reload drops its reply)
    await b.evaluate(() => { window.__beforeReload = true; });
    await b.evaluate(() => setTimeout(() => [...document.querySelectorAll('#catalog-sources button')].find((x) => /Try again/.test(x.textContent)).click(), 0));
    await b.waitFor(() => !window.__beforeReload && !!document.querySelector('#catalog-sources .empty.is-error'), { what: 'a reloaded page with the card again' });
  } finally {
    await b.close();
  }
});
