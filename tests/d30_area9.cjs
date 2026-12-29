'use strict';
// Round 10 area 9 (docs/UI.md "Round 10, area 9: the player bar, title art and accessibility"). The hands-on audit:
// Options was dimmer text among labelled icons; the sheet's hidden bar title held the previous sheet's title; "For you"
// sat inside a live region; the × on posters was a 30 px target; a logo arriving (or failing to its name) moved the page.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_area9.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const js = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');
const html = fs.readFileSync('app/static/index.html', 'utf8');

test('Options is a labelled-icon action like its neighbours (⋯), not dimmer text', () => {
  assert.match(js, /optionsBtn = h\("button", \{ class: "player-action", type: "button", "aria-haspopup": "menu" \}, icon\("more"\), h\("span", \{\}, "Options"\)\)/,
    'before: class "btn btn-quiet" (--text-2) and the word alone');
});

test('Home\'s shelves are no live region (each refresh read "For you" and every title); the empty message is the status', () => {
  assert.match(html, /<div id="home-shelves"><\/div>/);
  assert.match(js, /h\("p", \{ class: "muted discovery-empty", role: "status" \}/);
});

test('on touch the × on a poster is a 44 px target and always shows (WCAG 2.5.8)', () => {
  const touch = css.slice(css.indexOf('@media (hover: none) {\n  /* Round 10 area 9'));
  assert.match(touch, /\.card-remove \{ top: 0; right: 0; width: 44px; height: 44px; opacity: 1; \}/, 'before: 30 px');
});

const TITLE = (id, name, logo) => ({ id, kind: 'movie', title: name, year: '2004', description: 'A film.', poster: null, backdrop: null,
  rating: '', runtime: '', genres: [], cast: [], directors: [], episodes: [], logo });
const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0 };

test('a sheet\'s hidden bar title is its own from the start, never the last sheet\'s', { skip }, async () => {
  const b = await launch({ answers: {
    '/api/entertainment/title/movie/tt0000001': TITLE('tt0000001', 'First Film'),
    '/api/entertainment/title/movie/tt0000002': TITLE('tt0000002', 'Second Film'),
    '/api/entertainment/availability/movie/tt0000001': NOTHING, '/api/entertainment/availability/movie/tt0000002': NOTHING,
  } });
  try {
    await b.open('#/title/movie/tt0000001');
    await b.waitFor(() => document.querySelector('#title-dialog-heading')?.textContent === 'First Film', { what: 'the first sheet' });
    // Scrolled under, the bar takes the title (the old path), then the next sheet opens.
    await b.evaluate(() => { document.querySelector('#title-bar-title').textContent = 'First Film'; location.hash = '#/title/movie/tt0000002'; });
    await b.waitFor(() => document.querySelector('#title-dialog-heading')?.textContent === 'Second Film', { what: 'the second sheet' });
    assert.equal(await b.evaluate(() => document.querySelector('#title-bar-title').textContent), 'Second Film', 'before: "First Film"');
  } finally {
    await b.close();
  }
});

for (const [name, art, want] of [['while it loads', () => new Promise(() => {}), 'SPAN'], ['when it fails, its name', null, 'SPAN']]) {
  test(`a title's logo keeps one box ${name} (no shift)`, { skip }, async () => {
    const answers = { '/api/entertainment/title/movie/tt0000003': TITLE('tt0000003', 'Logo Film', 'https://example.test/logo.png'),
      '/api/entertainment/availability/movie/tt0000003': NOTHING };
    if (art) answers['/api/entertainment/art'] = art; // else unanswered: a 404, so the logo fails
    const b = await launch({ answers });
    try {
      await b.open('#/title/movie/tt0000003');
      const box = await b.waitFor((tag) => {
        const el = document.querySelector('#title-dialog-heading > .title-logo');
        return el?.tagName === tag && { tag: el.tagName, height: el.offsetHeight, text: el.textContent }; // its layout box (the sheet may still be scaling in)
      }, { what: `the logo's ${want}` }, want);
      assert.equal(box.height, 120, 'one height for the logo and its name: before, 0 px until it loaded, then the text\'s own');
      assert.equal(box.text, 'Logo Film', 'day 33: the name is in the box from the first frame, loading or failed');
    } finally {
      await b.close();
    }
  });
}

// The desk's review of #358 (items 1, 2, 3).
test('on a phone the title page\'s logo box is 72 px, as the hero\'s (Play doesn\'t sit 50-70 px lower)', () => {
  const phone = css.slice(css.indexOf('@media (max-width: 767px) {'));
  assert.match(phone, /\.hero-logo,\n\s+\.title-logo \{\n\s+min-height:72px;/, 'before: 120 px on every width');
});

for (const [name, viewport, mobile, box] of [['a laptop', { width: 1280, height: 800 }, false, 120], ['a phone', { width: 390, height: 844 }, true, 72]]) {
  test(`on ${name} a long name in place of a failed logo grows down from its box, never above it`, { skip }, async () => {
    const long = 'The Lord of the Rings: The Fellowship of the Ring';
    const b = await launch({ answers: { '/api/entertainment/title/movie/tt0000004': TITLE('tt0000004', long, 'https://example.test/logo.png'),
      '/api/entertainment/availability/movie/tt0000004': NOTHING }, viewport, mobile });
    try {
      await b.open('#/title/movie/tt0000004');
      await b.waitFor(() => !!document.querySelector('#title-dialog-heading > span.title-logo'),
        { what: 'the name in place of the logo' });
      const got = await b.evaluate(async () => {
        await document.fonts.ready;
        const el = document.querySelector('#title-dialog-heading > span.title-logo');
        const r = el.getBoundingClientRect(), text = document.createRange();
        text.selectNodeContents(el);
        // A Range includes Inter's extra ascent. Measure the top of the ink on the first line.
        const css = getComputedStyle(el), ctx = document.createElement('canvas').getContext('2d');
        ctx.font = `${css.fontWeight} ${css.fontSize} ${css.fontFamily}`;
        const m = ctx.measureText(el.textContent);
        const textTop = text.getClientRects()[0].top + m.fontBoundingBoxAscent - m.actualBoundingBoxAscent;
        return { box: el.offsetHeight, top: r.top, textTop };
      });
      assert.ok(got.box >= box, `at least the logo's box (${got.box} px)`);
      assert.ok(got.textTop >= got.top - 1, `the name starts inside its box, not above it (before: ${long} rose 45-76 px)`);
    } finally {
      await b.close();
    }
  });
}

test('New picks keeps the keyboard focus on its redrawn button', () => {
  const home = js.slice(js.indexOf('async function loadHome('), js.indexOf('\n}\n', js.indexOf('async function loadHome(')));
  assert.match(home, /if \(refresh\) \$\("\.picks-refresh", shelves\)\?\.focus\(\);/, 'before: focus fell to the page');
});
