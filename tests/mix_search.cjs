// Open the shipped results page. A single answer has a full-size title and keeps its existing action.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { chrome, launch } = require('./sheet_browser.js');

const movie = { id: 'tt0000073', title: 'The further adventures of a family living near the sea', kind: 'movie',
  year: '2024', genres: ['Drama'], tint: 'ff0000-005544-337799-331144' };
const file = { media: { id: 22, title: 'Harbour', kind: 'video', rel_path: 'Harbour.mp4', size: 1e8 } };
const group = { name: 'Harbour', key: 'movie:22', files: [file], file_count: 1, kind: 'movie', year: '2016' };
function results(film) {
  return {
    '/api/library': { items: [group], total: 1, page: 1, page_size: 24, errors: [] },
    '/api/entertainment/catalog': req => {
      const items = new URLSearchParams(req.query).get('kind') === 'movie' ? [film] :
        [1, 2].map(i => ({ ...movie, id: 'tt000005' + i, title: 'Harbour ' + i, kind: 'series' }));
      return { items, total: items.length, has_more: false, errors: [] };
    },
    ['/api/entertainment/title/movie/' + film.id]: film,
    ['/api/entertainment/availability/movie/' + film.id]: { local: [], downloads: [], partial: false },
  };
}

for (const [width, height] of [[320, 568], [390, 844], [1440, 900]]) {
  test('One library match, one movie, two series at ' + width, { skip: !chrome() }, async () => {
    const b = await launch({ viewport: { width, height }, mobile: width < 768, answers: results(movie) });
    try {
      await b.open('#/search?q=Harbour');
      await b.waitFor(() => document.querySelectorAll('.search-group .card').length === 4);
      await b.evaluate(async () => { await document.fonts.ready; });
      const layout = await b.evaluate(() => [...document.querySelectorAll('.search-group .card')].map(card => {
        const r = card.getBoundingClientRect(), art = card.querySelector('.poster').getBoundingClientRect();
        const label = card.querySelector('.card-title'), t = label.getBoundingClientRect();
        return { single: card.matches(':only-child'), horizontal: t.left > art.right,
          inside: r.left >= 0 && r.right <= innerWidth && t.right <= r.right,
          readable: label.scrollWidth <= label.clientWidth && label.scrollHeight <= label.clientHeight + 1,
          tint: getComputedStyle(card).backgroundImage.includes('rgb(255, 0, 0)'),
          native: card.matches('button[type="button"]') };
      }));
      assert.equal(layout.filter(item => item.single).length, 2);
      assert.ok(layout.every(item => item.inside && item.native && item.horizontal === item.single && (!item.single || item.readable)), JSON.stringify(layout));
      assert.equal(layout.filter(item => item.tint).length, 1, 'a single catalog match uses its existing poster colour');
      const shelf = '.search-group .collection-film:only-child';
      await b.evaluate(sel => document.querySelector(sel).focus(), shelf);
      await b.key('Enter');
      await b.waitFor(() => document.querySelector('.collection-files[open] .btn-primary'));
      await b.key('Escape');
      // Closed means the dialog's close handler has run (it removes the dialog and hands focus back to the card).
      // [open] goes a task earlier; a press in that gap had its card refocused and scrolled away mid-press (docs/COLD-SEARCH.md).
      await b.waitFor(() => !document.querySelector('.collection-files'), { what: 'the closed dialog removed' });
      const catalog = '.search-group .card.has-tint:only-child';
      await b.evaluate(sel => document.querySelector(sel).scrollIntoView({ block: 'center', behavior: 'instant' }), catalog);
      await b.click(catalog);
      await b.waitFor(() => document.querySelector('#title-dialog[open] #title-dialog-heading')?.textContent);
      assert.equal(await b.evaluate(() => document.querySelector('#title-dialog-heading').textContent), movie.title);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

for (const title of ['M', movie.title]) {
  test('Tab clears the phone dock before Enter on ' + title, { skip: !chrome() }, async () => {
    const film = { ...movie, title, rating: '8.1' };
    const b = await launch({ viewport: { width: 320, height: 568 }, mobile: true, answers: results(film) });
    try {
      await b.open('#/search?q=Harbour');
      await b.send('Page.bringToFront');
      await b.waitFor(() => document.querySelectorAll('.search-group .card').length === 4 &&
        !document.getAnimations().some(a => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity));
      await b.evaluate(async () => { await document.fonts.ready; });
      assert.equal(await b.evaluate(() => scrollY), 0);
      // Let native keyboard scrolling position the cards. No focus() or scrollIntoView().
      const onLibrary = () => document.activeElement.matches('.search-group .collection-film');
      for (let n = 0; n < 12 && !await b.evaluate(onLibrary); n++) await b.key('Tab');
      assert.ok(await b.evaluate(onLibrary), 'Tab reached the playable library match');
      // Movies has one result, so it has no "See all" (fecff16bf, docs/COLD-SEARCH.md): the next Tab is its card.
      assert.ok(await b.evaluate(() => document.querySelector('[aria-label="Movies"] .shelf-link').hidden), 'no See all over one movie');
      await b.key('Tab');
      await b.waitFor(async () => {
        const top = scrollY;
        for (let i = 0; i < 4; i++) await new Promise(requestAnimationFrame);
        return scrollY === top;
      }, { what: 'native focus scrolling to settle' });
      const view = await b.evaluate(() => {
        const card = document.querySelector('[aria-label="Movies"] .card');
        const meta = card.querySelector('.card-meta'), r = meta.getBoundingClientRect();
        const dock = document.querySelector('#tabbar').getBoundingClientRect();
        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        return { focused: card === document.activeElement, text: meta.textContent, top: r.top,
          bottom: r.bottom, dock: dock.top, visible: dock.height > 0, hit: card.contains(hit) };
      });
      assert.match(view.text, /2024.*8\.1/);
      assert.ok(view.focused && view.visible && view.top >= 0 && view.bottom <= view.dock && view.hit, JSON.stringify(view));
      await b.key('Enter');
      await b.waitFor(name => document.querySelector('#title-dialog[open] #title-dialog-heading')?.textContent === name, {}, title);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('A library match takes its own two corners and ignores malformed colour data', { skip: !chrome() }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/library': req => {
      const valid = new URLSearchParams(req.query).get('q') === 'Red';
      const title = { ...movie, tint: valid ? movie.tint : 'fff-000-111-222' };
      return { items: [{ ...group, title, name: valid ? 'Red' : 'Blue' }], total: 1, page: 1, page_size: 24, errors: [] };
    },
    '/api/entertainment/catalog': { items: [], total: 0, has_more: false },
  } });
  try {
    await b.open('#/search?q=Red');
    const item = '.search-group .collection-film';
    await b.waitFor(() => document.querySelector('.search-group .collection-film .card-title')?.textContent === 'Red');
    const color = sel => getComputedStyle(document.querySelector(sel)).backgroundImage;
    assert.match(await b.evaluate(color, item), /rgb\(255, 0, 0\).*rgb\(51, 17, 68\)/);
    await b.evaluate(() => { location.hash = '#/search?q=Blue'; });
    await b.waitFor(() => document.querySelector('.search-group .collection-film .card-title')?.textContent === 'Blue');
    assert.equal(await b.evaluate(sel => document.querySelector(sel).style.getPropertyValue('--c0'), item), '');
    assert.doesNotMatch(await b.evaluate(color, item), /rgb\(255, 0, 0\)/);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
