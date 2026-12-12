'use strict';
// Day 34 (docs/SOURCES.md "Day 34: source health from Rackett"): render test for the per-source health table
// under a Rackett aggregate catalog on Connections, asserting zero console errors.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_source_health_ui.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };

test('Connections renders per-source health table for Rackett and hides it when not offered, with no console error', { skip }, async () => {
  const catalogs = [
    {
      id: 'catalog_rackett', name: 'Rackett', url: 'http://rackett:9117/api/v2.0/indexers/all/results/torznab',
      items: 0, health: { status: 'ok', checked_at: 1796628200 },
      source_health: {
        checked_at: 1796628200, offered: true, error: null, unreachable: false,
        sources: [
          { id: 'bitmagnet', name: 'Bitmagnet', enabled: true, status: 'healthy', failing: false,
            consecutive_failures: 0, latency_ms: 500, median_latency_ms: 549, last_success: 1796628184, last_results: 6, last_error: null },
          { id: '1337x', name: '1337x', enabled: true, status: 'failing', failing: true,
            consecutive_failures: 4, latency_ms: 9600, median_latency_ms: 12141, last_success: null, last_results: 0,
            last_error: 'Cloudflare challenge timed out' },
          { id: '0day', name: '0dayfiles-api', enabled: false, status: 'untested', failing: false,
            consecutive_failures: 0, latency_ms: null, median_latency_ms: null, last_success: null, last_results: null, last_error: null },
        ],
      },
    },
    {
      id: 'catalog_jackett', name: 'Jackett', url: 'http://jackett:9117/api/v2.0/indexers/all/results/torznab',
      items: 0, health: { status: 'ok', checked_at: 1796628200 },
      source_health: { checked_at: 1796628200, offered: false, error: null, unreachable: false, sources: [] },
    },
  ];
  const b = await launch({ answers: {
    '/api/auth/session': ADMIN,
    '/api/catalogs': catalogs,
    '/api/providers': [{ id: 'catalog_rackett', name: 'Rackett', enabled: true }],
    '/api/admin/family': { show_adult: false, words: 'Members never see adult results.' },
  } });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', {
      source: '(() => { const orig = console.error; console.error = (...a) => { window.__sbxErrors.push(a.map(String).join(" ")); return orig.apply(console, a); }; })();',
    });
    await b.open('#/connections');
    const tableText = await b.waitFor(() => {
      const tbl = document.querySelector('#catalog-sources table[aria-label="Indexer source health"]');
      return tbl && tbl.innerText;
    }, { what: 'per-source health table' });
    assert.match(tableText, /Bitmagnet[\s\S]*Healthy[\s\S]*549 ms[\s\S]*6/);
    assert.match(tableText, /1337x[\s\S]*Failing \(4\)[\s\S]*Cloudflare challenge timed out[\s\S]*12\.1 s/);
    assert.match(tableText, /0dayfiles-api[\s\S]*Off/);
    const counts = await b.evaluate(() => ({
      tables: document.querySelectorAll('#catalog-sources table[aria-label="Indexer source health"]').length,
      failingRows: document.querySelectorAll('#catalog-sources tr.is-failing').length,
      times: document.querySelectorAll('#catalog-sources .sh time').length,
    }));
    assert.equal(counts.tables, 1, 'only Rackett renders a table; Jackett (offered: false) renders none');
    assert.equal(counts.failingRows, 1);
    assert.ok(counts.times >= 2, 'checked_at and Bitmagnet last_success render <time>');
    const errs = await b.errors();
    assert.deepEqual(errs, [], `unexpected console/page errors: ${errs.join('; ')}`);
  } finally {
    await b.close();
  }
});

test('Connections shows unreachable note when Rackett health endpoint fails repeatedly, with no console error', { skip }, async () => {
  const catalogs = [
    {
      id: 'catalog_rackett', name: 'Rackett', url: 'http://rackett:9117/api/v2.0/indexers/all/results/torznab',
      items: 0, health: { status: 'ok', checked_at: 1796628200 },
      source_health: { checked_at: 1796628200, offered: true, error: 'timed out', unreachable: true, sources: [] },
    },
  ];
  const b = await launch({ answers: {
    '/api/auth/session': ADMIN,
    '/api/catalogs': catalogs,
    '/api/providers': [{ id: 'catalog_rackett', name: 'Rackett', enabled: true }],
    '/api/admin/family': { show_adult: false, words: 'Members never see adult results.' },
  } });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', {
      source: '(() => { const orig = console.error; console.error = (...a) => { window.__sbxErrors.push(a.map(String).join(" ")); return orig.apply(console, a); }; })();',
    });
    await b.open('#/connections');
    const note = await b.waitFor(() => document.querySelector('#catalog-sources .sh p')?.textContent, { what: 'unreachable note' });
    assert.match(note, /Health check failed \(timed out\) · alert active/);
    const errs = await b.errors();
    assert.deepEqual(errs, [], `unexpected console/page errors: ${errs.join('; ')}`);
  } finally {
    await b.close();
  }
});
