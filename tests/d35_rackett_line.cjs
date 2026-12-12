'use strict';
// Rackett recommended (docs/SOURCES.md "Rackett, the recommended indexer"): the administrator's Sources page and the
// first-run guide recommend Rackett in one calm line with a "Set up Rackett" link, beside the generic Torznab form,
// which still takes any feed. The real web app in headless Chrome, at a laptop's and a phone's size: the line is drawn
// once (also after leaving the page and coming back), it fits the screen, the link opens Rackett's quick start in a new
// tab, the field names it for screen readers, and nothing throws.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d35_rackett_line.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const QUICK_START = 'https://github.com/Vladimir-0001/rackett#quick-start';
const LINE = 'No indexer yet? Rackett is Clearstream’s companion search source: one Torznab address for all your torrent sites. Set up Rackett';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true, language: 'en', languages: ['en'] };
const STEPS = ['account', 'library', 'sources', 'downloads', 'outside', 'keys', 'ready'].map((id, i) => ({ id, title: `Title ${id}`, text: `Text ${i}` }));
const GUIDE = () => ({ steps: STEPS, pending: true, libraries: [], downloads: { state: 'ok', words: 'Connected.' }, vpn: null, outside: [], keys: [],
  sources: [{ id: 'internet_archive', name: 'Internet Archive', public: true, on: true, local: false, kind: 'public', words: 'Public-domain films.' }],
  working: 1, grab: { state: 'ok', words: 'Get & play asks Internet Archive.' } });
const SIZES = [['a laptop', { width: 1280, height: 800 }, false], ['a phone', { width: 390, height: 844 }, true]];

const rackett = () => {
  const lines = [...document.querySelectorAll('#catalog-rackett')];
  const a = lines[0]?.querySelector('a');
  const r = lines[0]?.getBoundingClientRect();
  return lines.length && {
    count: lines.length, text: lines[0].textContent, after: lines[0].previousElementSibling?.id,
    href: a?.href, target: a?.target, rel: a?.rel, fits: r.left >= 0 && r.right <= innerWidth && document.documentElement.scrollWidth <= innerWidth,
    described: document.querySelector('#catalog-url').getAttribute('aria-describedby'),
    type: document.querySelector('#catalog-mode option[value=index]').textContent,
    placeholder: document.querySelector('#catalog-url').placeholder,
  };
};

for (const [size, viewport, mobile] of SIZES) {
  test(`on ${size}: Sources recommends Rackett in one line, once, and keeps the generic form`, { skip }, async () => {
    const b = await launch({ viewport, mobile, answers: { '/api/auth/session': ADMIN, '/api/catalogs': [], '/api/providers': [] } });
    try {
      await b.open('#/connections');
      const drawn = await b.waitFor(rackett, { what: 'the Rackett line' });
      assert.deepEqual(drawn, {
        count: 1, text: LINE, after: 'catalog-url-hint', href: QUICK_START, target: '_blank', rel: 'noopener', fits: true,
        described: 'catalog-url-hint catalog-rackett', type: 'Indexer (Rackett, Jackett or Prowlarr)',
        placeholder: 'https://rackett.example.com/api/v2.0/indexers/all/results/torznab/api',
      });
      // The empty state arrives with the list, after the line (drawn when the page is wired).
      assert.match(await b.waitFor(() => document.querySelector('#catalog-sources')?.getAttribute('aria-busy') === 'false'
        && document.querySelector('#catalog-sources').innerText, { what: 'the empty state' }), /Rackett, Jackett or Prowlarr/);
      // Leave and come back: still one line (the page is wired once).
      await b.evaluate(() => { location.hash = '#/home'; });
      await b.waitFor(() => location.hash === '#/home', { what: 'Home' });
      await b.evaluate(() => { location.hash = '#/connections'; });
      await b.waitFor(() => document.querySelector('#catalog-sources')?.getAttribute('aria-busy') === 'false', { what: 'Sources again' });
      assert.equal((await b.evaluate(rackett)).count, 1);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });

  test(`on ${size}: the guide's Add your own indexer names Rackett first with the same line`, { skip }, async () => {
    const b = await launch({ viewport, mobile, answers: { '/api/auth/session': { ...ADMIN, firstrun: true }, '/api/firstrun': GUIDE } });
    try {
      await b.open('#/home');
      await b.waitFor(() => document.querySelector('dialog.firstrun-modal[open] h2'), { what: 'the guide' });
      for (let i = 0; i < 2; i++) await b.evaluate(() => [...document.querySelectorAll('dialog.firstrun-modal[open] button')].find((x) => x.textContent === 'Next').click());
      const found = await b.waitFor(() => {
        const d = [...document.querySelectorAll('dialog.firstrun-modal[open] details')].find((x) => /indexer/.test(x.querySelector('summary').textContent));
        if (!d) return null;
        d.open = true;
        const p = d.querySelector('form > p'), a = p?.querySelector('a'), r = p?.getBoundingClientRect(), box = d.closest('dialog').getBoundingClientRect();
        return p && { summary: d.querySelector('summary').textContent, text: p.textContent, href: a.href, target: a.target, rel: a.rel,
          fits: r.width > 0 && r.left >= box.left && r.right <= box.right,
          placeholder: d.querySelector('input[type=url]').placeholder };
      }, { what: 'the indexer form' });
      assert.deepEqual(found, { summary: 'Add your own indexer (Rackett, Jackett, Prowlarr)', text: LINE, href: QUICK_START, target: '_blank',
        rel: 'noopener', fits: true, placeholder: 'https://rackett.example.com/api/v2.0/indexers/all/results/torznab/api' });
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}
