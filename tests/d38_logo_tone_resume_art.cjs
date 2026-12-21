'use strict';
// Day 38 P0 (docs/ARTWORK.md "Day 38: title logos read on their art" and "Day 38: no black resume pictures"). The owner, on
// the iPhone app's Home: "it's a black screen thumbnail in the continue watching and that gladiator custom title font is
// unreadable against the creative". Gladiator's logo is drawn in black (0.0 relative luminance on its opaque pixels) and sat
// on its dark brown backdrop; the resume card showed the file's frame at 30 s, which is black in Ferris Bueller's Day Off.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d38_logo_tone_resume_art.cjs
// The real web app in headless Chrome at phone width (tests/sheet_browser.js), every API answered here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const ART = 'https://image.tmdb.org/t/p/';
const DARK_LOGO = `${ART}original/dark-logo.png`, LIGHT_LOGO = `${ART}original/light-logo.png`, RED_LOGO = `${ART}original/red-logo.png`;
const DARK_ART = `${ART}w1280/dark-art.jpg`, LIGHT_ART = `${ART}w1280/light-art.jpg`, RESUME_ART = `${ART}w1280/resume-art.jpg`;
// A logo is lettering on a transparent ground: three bars of the given colour.
const logo = (fill) => `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="120">${[0, 140, 280].map((x) =>
  `<rect x="${x}" y="20" width="110" height="80" fill="${fill}"/>`).join('')}</svg>`;
const flat = (fill) => `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="${fill}"/></svg>`;
const PICTURES = { [DARK_LOGO]: logo('#262220'), [LIGHT_LOGO]: logo('#f4f1ea'), [RED_LOGO]: logo('#ff2020'),
  [DARK_ART]: flat('#2b1d14'), [LIGHT_ART]: flat('#e9e4da'), [RESUME_ART]: flat('#6a5a3c') };
// The NAS's art route, which answers the picture its `u` names (an unknown one is a 404, as a gone one is).
const art = (missing = []) => (req) => {
  const u = new URLSearchParams(req.query).get('u');
  return PICTURES[u] && !missing.includes(u) ? text(PICTURES[u], 'image/svg+xml') : reply(404, { detail: 'gone' });
};
const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0 };
const title = (id, name, logoUrl, backdrop) => ({ id, kind: 'movie', title: name, year: '2000', description: 'A film.', poster: null,
  backdrop, rating: '', runtime: '', genres: [], cast: [], directors: [], episodes: [], logo: logoUrl });

// What the viewer sees of a logo box: is it in, is it drawn light, and is the name still there for a reader.
const logoLook = (sel) => {
  const box = document.querySelector(sel), img = box?.querySelector('img');
  if (!box || !img) return null;
  return { text: box.textContent, loaded: box.classList.contains('is-loaded'), dark: box.classList.contains('is-dark-logo'),
    filter: getComputedStyle(img).filter, opacity: Number(getComputedStyle(img).opacity), color: getComputedStyle(box).color,
    cross: img.getAttribute('crossorigin') };
};

for (const [where, sel, open] of [['the title sheet', '#title-dialog-heading .title-logo', '#/title/movie/tt3800001'],
  ['Home\'s hero', '.hero-logo', '#/home']]) {
  test(`${where}: a dark logo on dark art is drawn off-white on a dark halo, and its name stays the heading's text`, { skip }, async () => {
    const film = title('tt3800001', 'Dark Logo Film', DARK_LOGO, DARK_ART);
    const b = await launch({ ...PHONE, answers: { '/api/entertainment/art': art(), '/api/entertainment/title/movie/tt3800001': film,
      '/api/entertainment/availability/movie/tt3800001': NOTHING,
      '/api/entertainment/recommendations': { hero: film, for_you: [], explore: [], personalized: true, stale: false } } });
    try {
      await b.open(open);
      await b.evaluate(`window.__logo = ${logoLook}`);
      const got = await b.waitFor((s) => { const l = window.__logo(s); return l?.loaded && l.opacity === 1 ? l : null; }, { what: 'the logo in' }, sel);
      assert.equal(got.dark, true, 'before: drawn in its own near-black, unreadable on its dark art');
      assert.match(got.filter, /invert\(0\.94\)/, 'drawn off-white');
      assert.match(got.filter, /drop-shadow/, 'on the halo');
      assert.equal(got.text, 'Dark Logo Film', 'still the heading\'s text, for a reader');
      assert.match(got.color, /, 0\)$/, 'the name gives way to the logo (transparent), as before');
      assert.equal(got.cross, 'anonymous', 'the canvas that measured it stays readable');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

for (const [id, name, logoUrl, backdrop] of [['tt3800002', 'Light Logo Film', LIGHT_LOGO, LIGHT_ART], ['tt3800003', 'Red Logo Film', RED_LOGO, DARK_ART]]) {
  test(`${name}: a readable logo keeps its own colours and gets the dark halo`, { skip }, async () => {
    const b = await launch({ ...PHONE, answers: { '/api/entertainment/art': art(), [`/api/entertainment/title/movie/${id}`]: title(id, name, logoUrl, backdrop),
      [`/api/entertainment/availability/movie/${id}`]: NOTHING } });
    try {
      await b.open(`#/title/movie/${id}`);
      await b.evaluate(`window.__logo = ${logoLook}`);
      const got = await b.waitFor(() => { const l = window.__logo('#title-dialog-heading .title-logo'); return l?.loaded && l.opacity === 1 ? l : null; }, { what: `${id}'s logo in` });
      assert.equal(got.dark, false, 'a light or bright logo keeps its own colours');
      assert.doesNotMatch(got.filter, /invert/);
      assert.match(got.filter, /drop-shadow/, 'the halo, so a pale logo reads on a pale sky');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

// The resume card ("Pick up where you left off") and the Continue watching row.
const film = (id, name, backdrop) => ({ media_id: id, position: 1200, duration: 6180, played_at: 1796680000 - id, updated_at: 1796680000 - id,
  media: { id, title: `${name}.mp4`, kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1796680000, rel_path: `Films/${name}.mp4`,
    has_poster: false, browser_playable: true },
  display: { title: name, subtitle: '1986', kind: 'movie', title_id: `tt39${id}`, backdrop, poster: null } });
const BLACK = flat('#000');
const resumeLook = () => {
  const thumb = document.querySelector('.continuity-thumb');
  if (!thumb) return null;
  const img = thumb.querySelector('img');
  return { src: img?.getAttribute('src') ?? null, done: !img || (img.complete && img.naturalWidth > 0), fallback: !!thumb.querySelector('.continuity-thumb-fb') };
};
const resumeHome = (entries, missing = []) => ({ '/api/entertainment/art': art(missing), '/api/playback': entries, '/api/playback/next-up': [],
  '/api/media/901/thumbnail': text(BLACK, 'image/svg+xml'), '/api/media/902/thumbnail': text(BLACK, 'image/svg+xml'),
  '/api/entertainment/recommendations': { hero: null, for_you: [], explore: [], personalized: true, stale: false } });

test('the resume card shows the title\'s own art, as the Continue watching row does, never the file\'s black frame first', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: resumeHome([film(901, 'Resume Film', RESUME_ART), film(902, 'Row Film', RESUME_ART)]) });
  try {
    await b.open('#/home');
    await b.evaluate(`window.__resume = ${resumeLook}`);
    const got = await b.waitFor(() => { const r = window.__resume(); return r?.done && r.src ? r : null; }, { what: 'the resume picture' });
    assert.match(decodeURIComponent(got.src), /\/api\/entertainment\/art\?u=.*resume-art\.jpg/, 'before: /api/media/901/thumbnail, the file\'s frame');
    const row = await b.waitFor(() => [...document.querySelectorAll('section.shelf[aria-label="Continue watching"] .poster img')]
      .map((i) => decodeURIComponent(i.getAttribute('src'))).filter(Boolean), { what: 'the row\'s picture' });
    assert.ok(row.some((s) => s.includes('resume-art.jpg')), 'the row shows the same art');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a title whose art fails falls back to the file\'s frame, then to the icon: never a broken picture', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: resumeHome([film(901, 'Resume Film', RESUME_ART)], [RESUME_ART]) });
  try {
    await b.open('#/home');
    await b.evaluate(`window.__resume = ${resumeLook}`);
    const got = await b.waitFor(() => { const r = window.__resume(); return r?.done && r.src?.includes('/thumbnail') ? r : null; }, { what: 'the frame after the art failed' });
    assert.equal(got.src, '/api/media/901/thumbnail?v=1796680000');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
  const c = await launch({ mobile: true, viewport: { width: 320, height: 568 }, answers: { ...resumeHome([film(901, 'Resume Film', RESUME_ART)], [RESUME_ART]), '/api/media/901/thumbnail': reply(404, { detail: 'gone' }) } });
  try {
    await c.open('#/home');
    await c.evaluate(`window.__resume = ${resumeLook}`);
    await c.waitFor(() => window.__resume()?.fallback, { what: 'the icon after both failed' });
    const glyph = await c.evaluate(() => {
      const button = document.querySelector('.continuity-thumb');
      const icon = button.querySelector('.continuity-thumb-fb .icon');
      const a = button.getBoundingClientRect(), b = icon.getBoundingClientRect();
      return { dx: b.x + b.width / 2 - a.x - a.width / 2, dy: b.y + b.height / 2 - a.y - a.height / 2,
        width: b.width, height: b.height, color: getComputedStyle(icon).color };
    });
    assert.ok(glyph.width > 0 && glyph.height > 0 && Math.abs(glyph.dx) < 1 && Math.abs(glyph.dy) < 1, JSON.stringify(glyph));
    assert.equal(glyph.color, 'rgb(133, 133, 143)');
    assert.deepEqual(await c.errors(), []);
  } finally {
    await c.close();
  }
});
