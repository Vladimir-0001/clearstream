'use strict';
// Day 34: the title page's atmosphere (docs/UI.md "Day 34: the title page's atmosphere"). A title page takes a soft wash from
// its own poster: the server's four corner colours (`tint`, app/arttint.py) become `--a0..--a3` on #title-content and a
// translucent layer (#title-content::after) lies behind the page, over the sheet's grain, under every word. This renders the
// real page in real Chrome (tests/sheet_browser.js) and asserts on computed style and on rendered PIXELS, never on source text:
//   the wash is the tint (computed gradient), grey stays grey, no tint / a malformed one leaves the page as it was, a tint that
//   arrives with the details fades in (it does not flash) and never carries over to the next title, the words keep WCAG AA on
//   the brightest tint the server can send (every text box, measured on a screenshot with the words made transparent), more
//   contrast / forced colours turn it off, reduced motion removes the fade, no page error.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_title_atmosphere.cjs. Skipped without Chrome or Chromium (axe: AXE_CORE).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const npx = path.join(os.homedir(), '.npm/_npx');
const AXE = [process.env.AXE_CORE, ...(fs.existsSync(npx) ? fs.readdirSync(npx).map((d) => path.join(npx, d, 'node_modules/axe-core/axe.min.js')) : [])]
  .find((p) => p && fs.existsSync(p));
const art = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="${c}"/></svg>`)}`;
const film = (n, tint, extra = {}) => ({ id: `tt01000${n}`, kind: 'movie', title: `Atmosphere ${n}`, year: '1999', rating: '8.0', runtime: '100 min',
  description: 'A long evening in a small town. Nothing is quite what it seems, and everyone has somewhere else to be. The rest is the synopsis, which goes on for a while.',
  poster: art(extra.art || '#334455'), backdrop: art(extra.art || '#223344'), genres: ['Drama', 'Mystery'], cast: ['Ada Lovelace', 'Grace Hopper'], directors: ['Alan Turing'],
  country: 'UK', episodes: [], trailer: null, ...(tint === undefined ? {} : { tint }), ...extra });
const BRIGHT = 'e3e33b-e3e33b-e3e33b-e3e33b'; // glow() of a yellow poster: the brightest colour the server can send
const GREY = '8f8f8f-8f8f8f-8f8f8f-8f8f8f'; // glow() of a white poster: the brightest grey
const CASES = { yellow: BRIGHT, grey: GREY, cyan: '3be3e3-3be3e3-3be3e3-3be3e3', magenta: 'e33be3-e33be3-e33be3-e33be3', 'bright mix': 'e33b3b-e3e33b-3be34c-3b4ce3',
  navy: '1932ad-1932ad-1932ad-1932ad', plum: '9019ad-9019ad-373737-2b2b31', rust: 'ba411b-ba411b-ba411b-ba411b', 'near black': '2b2b31-2b2b31-2b2b31-2b2b31' };
// The page's art glow (#title-content::before, the blurred backdrop) lies under the wash: a bright poster brings the brightest glow
// AND the brightest tint together, so the words are checked on bright art too, not only the dark one every other case uses.
const BRIGHT_ART = [['yellow on yellow art', BRIGHT, '#e3e33b'], ['grey on white art', GREY, '#ffffff'], ['yellow on white art', BRIGHT, '#ffffff'],
  ['cyan on white art', '3be3e3-3be3e3-3be3e3-3be3e3', '#ffffff']];
const DESKTOP = { viewport: { width: 1280, height: 1500 }, mobile: false };
const PHONE = { viewport: { width: 390, height: 1500 }, mobile: true };

async function sheet(title, profile = DESKTOP, extra = {}) {
  const b = await launch({ ...profile, answers: { [`/api/entertainment/title/movie/${title.id}`]: title, ...extra } });
  await b.open(`#/title/movie/${title.id}`);
  await b.waitFor(() => document.querySelector('#title-dialog[open] #title-dialog-heading'), { what: 'the sheet' });
  return b;
}
const settled = (b) => b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'settled' });
const layer = (b) => b.evaluate(() => {
  const c = document.querySelector('#title-content'), s = getComputedStyle(c, '::after');
  return { cls: c.className, style: c.getAttribute('style') || '', opacity: Number(s.opacity), image: s.backgroundImage, z: s.zIndex, events: s.pointerEvents, position: s.position,
    display: s.display, transition: s.transitionDuration, a: [0, 1, 2, 3].map((i) => c.style.getPropertyValue(`--a${i}`)), text3: getComputedStyle(c).getPropertyValue('--text-3').trim() };
});
const rgbs = (css) => [...css.matchAll(/rgba?\(([^)]*)\)/g)].map((m) => m[1].split(/[ ,/]+/).filter(Boolean).map(Number));

test('a tinted title: the page carries its four colours as a soft wash behind the words', { skip }, async () => {
  const b = await sheet(film(1, 'c04040-4040c0-40c040-c0c040'));
  try {
    await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
    await settled(b);
    const l = await layer(b);
    assert.equal(l.opacity, 1);
    assert.equal(l.z, '-1', 'behind the page');
    assert.equal(l.events, 'none');
    assert.equal(l.position, 'absolute');
    assert.equal((l.image.match(/radial-gradient/g) || []).length, 4, 'four corners, one mesh');
    // each corner colour is the tint's own hue (its channels are kept in the proportion the server sent)
    for (const [i, want] of [[0, [192, 64, 64]], [1, [64, 64, 192]], [2, [64, 192, 64]], [3, [192, 192, 64]]]) {
      const [r, g, bl, a] = rgbs(l.a[i])[0];
      assert.deepEqual([r, g, bl], want, `corner ${i}`);
      assert.ok(a > 0.2 && a <= 0.6, `corner ${i} is a wash, not a block (alpha ${a})`);
    }
    for (const [r, g, bl] of want4(l.image)) assert.ok([r, g, bl].every(Number.isFinite));
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});
// the computed gradient lists every corner's colour (Chrome writes rgba(r, g, b, a))
const want4 = (image) => rgbs(image).filter((c) => c.length >= 3 && c.slice(0, 3).some((v) => v > 0));

test('the wash is as strong as keeps the words at AA: a pale tint washes thinly, a deep one more', { skip }, async () => {
  const b = await sheet(film(2, 'e3e33b-1932ad-e3e33b-1932ad'));
  try {
    await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
    const l = await layer(b);
    const alpha = l.a.map((v) => rgbs(v)[0][3]);
    assert.ok(alpha[0] < 0.25, `yellow washes thinly (${alpha[0]})`);
    assert.ok(alpha[1] > 0.45, `navy washes fully (${alpha[1]})`);
    assert.notEqual(l.text3, '#85858f', 'the dim labels are one step lighter while a wash is on');
    // the art glow under it dims by the brightest corner (a pale poster brings a bright glow), and comes back without the wash
    const glow = () => b.evaluate(() => Number(getComputedStyle(document.querySelector('#title-content'), '::before').opacity));
    await settled(b);
    const dimmed = await glow();
    assert.ok(dimmed < 0.35 * 0.3, `a yellow corner dims the glow (${dimmed})`);
    await b.evaluate(() => document.querySelector('#title-content').classList.remove('has-atmos'));
    assert.equal(await glow(), 0.35, 'no wash: the glow as it was');
  } finally { await b.close(); }
  const navy = await sheet(film(3, '1932ad-1932ad-1932ad-1932ad'));
  try {
    await navy.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
    await settled(navy);
    assert.equal(await navy.evaluate(() => Number(getComputedStyle(document.querySelector('#title-content'), '::before').opacity)), 0.35, 'a dark poster keeps its whole glow');
  } finally { await navy.close(); }
});

test('a grey or near-black tint stays neutral: no hue is invented', { skip }, async () => {
  for (const tint of [GREY, '505050-505050-373737-373737', '2b2b31-2b2b31-2b2b31-2b2b31']) {
    const b = await sheet(film(3, tint));
    try {
      await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
      await settled(b);
      const l = await layer(b);
      for (const v of l.a) { const [r, g, bl] = rgbs(v)[0]; assert.ok(Math.abs(r - g) <= 6 && Math.abs(g - bl) <= 6, `${v} is grey`); }
      // and what is drawn: a patch of the body's wash (no words there) has no colour cast
      // (the sheet's own ground is a touch blue, and the grain has noise, so: no more cast than the page has without the wash)
      const spread = await bodyPatchSpread(b);
      await b.evaluate(() => document.querySelector('#title-content').classList.remove('has-atmos'));
      await settled(b);
      const bare = await bodyPatchSpread(b);
      assert.ok(spread <= bare + 3, `the rendered wash is neutral (channel spread ${spread}, ${bare} without it)`);
    } finally { await b.close(); }
  }
});
// A strip of the sheet's body at its right edge, where no word is: the largest gap between its colour channels.
async function bodyPatchSpread(b) {
  const at = await b.evaluate(() => { const r = document.querySelector('#title-dialog').getBoundingClientRect(), t = document.querySelector('.title-body').getBoundingClientRect(); return { x: r.right - 24, y: t.top + 60 }; });
  const shot = await b.send('Page.captureScreenshot', { format: 'png' });
  return b.evaluate(async (data, a) => {
    const img = new Image(); img.src = `data:image/png;base64,${data}`; await img.decode();
    const s = img.width / innerWidth, c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
    const g = c.getContext('2d'); g.drawImage(img, 0, 0);
    const px = g.getImageData(Math.round(a.x * s) - 10, Math.round(a.y * s), 20, 40).data; let worst = 0;
    for (let i = 0; i < px.length; i += 4) worst = Math.max(worst, Math.max(px[i], px[i + 1], px[i + 2]) - Math.min(px[i], px[i + 1], px[i + 2]));
    return worst;
  }, shot.data, at);
}

test('no tint, or one that is not four hex colours: the page is as it was (no layer, nothing in the style)', { skip }, async () => {
  for (const tint of [undefined, '', 'c04040-4040c0-40c040', 'c04040-4040c0-40c040-c0c040-aaaaaa', 'zzzzzz-4040c0-40c040-c0c040', 'url(x)-4040c0-40c040-c0c040', 'C04040-4040c0-40c040-c0c040']) {
    const b = await sheet(film(4, tint));
    try {
      await settled(b);
      const l = await layer(b);
      assert.doesNotMatch(l.cls, /has-atmos/, `tint ${JSON.stringify(tint)}`);
      assert.equal(l.opacity, 0);
      assert.deepEqual(l.a, ['', '', '', '']);
      assert.doesNotMatch(l.style, /--a\d/);
      assert.equal(l.text3, '#85858f', 'the labels keep their grey');
      assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
    } finally { await b.close(); }
  }
});

test('a tint that arrives with the details fades in over the card preview, with no flash; the next title never wears the last one’s colours', { skip }, async () => {
  const preview = film(5, '');
  const full = film(5, 'e3943b-3b4ce3-ba411b-1932ad');
  const next = film(6, '');
  let release;
  const held = new Promise((r) => { release = r; });
  const b = await launch({ ...DESKTOP, viewport: { width: 1280, height: 900 }, answers: {
    '/api/entertainment/recommendations': { hero: null, for_you: [preview, next], explore: [] },
    [`/api/entertainment/title/movie/${preview.id}`]: async () => { await held; return full; },
    [`/api/entertainment/title/movie/${next.id}`]: next } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card').length >= 2, { what: 'the cards' });
    // Day 35 (CI-flake team; 2 of 10 under load, the press landed on MAIN at y 628 with the card at y 307): Home's hero
    // skeleton folds from its full height to an 88 px band once Home has loaded, and under load it folded between the
    // click's measure and its press. The card is pressed once Home is done loading and the card is under the press point.
    await b.waitFor(() => {
      if (document.querySelector('.view:not([hidden]) [aria-busy="true"]')) return null;
      const el = document.querySelector('#home-shelves .rail .card');
      el.scrollIntoView({ block: 'center' });
      const r = el.getBoundingClientRect();
      return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('.card') === el || null;
    }, { what: 'Home loaded, the card under the press point' });
    await b.click('#home-shelves .rail .card');
    await b.waitFor(() => document.querySelector('#title-dialog[open] #title-dialog-heading'), { what: 'the sheet, from the preview' });
    await settled(b);
    let l = await layer(b);
    assert.doesNotMatch(l.cls, /has-atmos/, 'the preview has no tint: today’s page');
    assert.equal(l.opacity, 0);
    release();
    // the layer comes in by a fade (700 ms), not in one frame: sample its opacity from the first frame it exists
    const seen = await b.evaluate(() => new Promise((resolve) => {
      const c = document.querySelector('#title-content'), out = [], t0 = performance.now();
      const tick = () => { out.push([Number(getComputedStyle(c, '::after').opacity), Number(getComputedStyle(c, '::before').opacity)]); if (performance.now() - t0 < 1200) requestAnimationFrame(tick); else resolve(out); };
      tick();
    }));
    // the art glow under it dims (a pale corner, --g) along the same fade: never a step from its whole strength to the dimmed one
    const glows = seen.map((v) => v[1]), drop = glows[0] - glows.at(-1);
    assert.ok(glows[0] > 0.3 && drop > 0.15, `the glow starts whole and ends dimmed (${glows[0]} to ${glows.at(-1)})`);
    assert.ok(glows.some((v) => v < glows[0] - 0.1 * drop && v > glows.at(-1) + 0.1 * drop), `it dims through the middle (${glows.filter((v, i) => i % 6 === 0).map((v) => v.toFixed(3)).join(' ')})`);
    assert.ok(glows.every((v, i) => i === 0 || glows[i - 1] - v < 0.5 * drop), 'no frame takes half the dip at once');
    seen.splice(0, seen.length, ...seen.map((v) => v[0]));
    assert.equal(seen.at(-1), 1, 'the wash arrived');
    assert.ok(seen.some((v) => v > 0.05 && v < 0.95), `it faded in through the middle (${seen.filter((v, i) => i % 6 === 0).map((v) => v.toFixed(2)).join(' ')})`);
    assert.ok(seen.every((v, i) => i === 0 || v >= seen[i - 1] - 1e-9), 'and only ever got stronger: no flash');
    // another title in the same sheet: the last one's wash is gone at once, never shown under the next title
    await b.evaluate(() => document.querySelector('#title-dialog').close());
    await b.waitFor(() => !document.querySelector('#title-dialog[open]') && !('atmos' in document.querySelector('#title-content').dataset), { what: 'the close (its event comes a task later)' });
    // a closed page keeps nothing of its wash: no class, no colours, no glow dimmer, no key
    l = await layer(b);
    assert.doesNotMatch(l.cls, /has-atmos/, 'closed: the class is gone');
    assert.deepEqual(l.a, ['', '', '', ''], 'closed: --a0..--a3 cleared');
    assert.doesNotMatch(l.style, /--a\d|--g:/, 'closed: nothing left in the style');
    assert.equal(await b.evaluate(() => document.querySelector('#title-content').dataset.atmos), undefined);
    await b.evaluate((id) => { location.hash = `#/title/movie/${id}`; }, next.id);
    await b.waitFor(() => document.querySelector('#title-dialog[open] #title-dialog-heading')?.textContent.includes('Atmosphere 6'), { what: 'the next sheet' });
    await settled(b);
    l = await layer(b);
    assert.doesNotMatch(l.cls, /has-atmos/);
    assert.equal(l.opacity, 0, 'no trace of the last title’s wash');
    assert.doesNotMatch(l.style, /--a\d|--g:/, 'the next (untinted) title carries none of the last one’s colours');
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('more contrast and forced colours turn the wash off; reduced motion removes its fade', { skip }, async () => {
  const b = await sheet(film(7, GREY));
  try {
    await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
    await settled(b);
    assert.match((await layer(b)).transition, /0\.7s/);
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    assert.ok((await layer(b)).transition.split(',').every((v) => parseFloat(v) < 0.001), 'no fade for reduced motion');
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-contrast', value: 'more' }] });
    await b.waitFor(() => getComputedStyle(document.querySelector('#title-content'), '::after').display === 'none', { what: 'more contrast: off' });
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'forced-colors', value: 'active' }] });
    await b.waitFor(() => getComputedStyle(document.querySelector('#title-content'), '::after').display === 'none', { what: 'forced colours: off' });
  } finally { await b.close(); }
});

// WCAG contrast of every word on the page against what is really drawn behind it. The words are made transparent, the page
// is photographed, and each text box's brightest pixel (the worst case for light words) is the background.
const MEASURE = async (shotData, boxes) => {
  const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  const L = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
  const img = new Image(); img.src = `data:image/png;base64,${shotData}`; await img.decode();
  const s = img.width / innerWidth, c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
  const g = c.getContext('2d'); g.drawImage(img, 0, 0);
  return boxes.map((bx) => {
    const x = Math.max(0, Math.floor(bx.x * s)), y = Math.max(0, Math.floor(bx.y * s)), w = Math.max(1, Math.min(img.width - x, Math.ceil(bx.w * s))), h = Math.max(1, Math.min(img.height - y, Math.ceil(bx.h * s)));
    const px = g.getImageData(x, y, w, h).data; let max = 0, min = 1, sum = 0, n = 0;
    for (let i = 0; i < px.length; i += 4) { const v = L(px[i], px[i + 1], px[i + 2]); max = Math.max(max, v); min = Math.min(min, v); sum += v; n++; }
    const t = L(...bx.color), ratio = (a, b) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    return { text: bx.text, zone: bx.zone, color: bx.color.join(','), worst: Math.min(ratio(t, max), ratio(t, min)), mean: ratio(t, sum / n) };
  });
};
const COLLECT = () => {
  const dialog = document.querySelector('#title-dialog'), clip = dialog.getBoundingClientRect(), out = [];
  const walker = document.createTreeWalker(document.querySelector('#title-content'), NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const text = n.textContent.replace(/\s+/g, ' ').trim(), el = n.parentElement;
    if (!text || !el || el.closest('[hidden], svg, script, style')) continue;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none' || Number(cs.opacity) === 0) continue;
    const m = /rgba?\(([^)]*)\)/.exec(cs.color), color = m[1].split(/[ ,/]+/).filter(Boolean).slice(0, 3).map(Number);
    const range = document.createRange(); range.selectNodeContents(n);
    for (const r of range.getClientRects()) {
      if (r.width < 2 || r.height < 4 || r.bottom < clip.top || r.top > clip.bottom || r.right < clip.left || r.left > clip.right) continue;
      out.push({ x: r.x, y: r.y, w: r.width, h: r.height, color, text: text.slice(0, 40), zone: el.closest('.title-hero') ? 'hero' : 'body' });
    }
  }
  return out;
};
async function contrast(b) {
  const boxes = await b.evaluate(COLLECT);
  await b.evaluate(() => { const s = document.createElement('style'); s.id = 'x-clear'; s.textContent = '#title-dialog *, #title-dialog *::before, #title-dialog *::after { color:transparent !important; -webkit-text-fill-color:transparent !important; text-shadow:none !important; caret-color:transparent !important; }'; document.head.append(s); });
  const shot = await b.send('Page.captureScreenshot', { format: 'png' });
  const got = await b.evaluate(MEASURE, shot.data, boxes);
  await b.evaluate(() => document.getElementById('x-clear').remove());
  return got;
}

for (const [pname, profile] of [['a laptop', DESKTOP], ['a phone', PHONE]]) {
  test(`${pname}: every word of the page keeps WCAG AA on the brightest tints the server can send`, { skip }, async () => {
    for (const [name, tint, backdrop] of [...Object.entries(CASES), ...BRIGHT_ART]) {
      const b = await sheet(film(8, tint, { art: backdrop }), profile);
      try {
        await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
        await settled(b);
        const got = await contrast(b);
        assert.ok(got.filter((g) => g.zone === 'body').length >= 6, 'the page’s words were found');
        const bad = got.filter((g) => g.zone === 'body' && g.worst < 4.5).map((g) => `${g.text} (${g.color}) ${g.worst.toFixed(2)}`);
        if (process.env.D34_DEBUG) console.log('D34', pname, name, 'worst body', Math.min(...got.filter((g) => g.zone === 'body').map((g) => g.worst)).toFixed(2));
        assert.deepEqual(bad, [], `${name} on ${pname}: words under 4.5:1`);
        // the hero's words sit on the art and its scrim; the wash must not make them any worse than the page without it
        await b.evaluate(() => document.querySelector('#title-content').classList.remove('has-atmos'));
        const without = await contrast(b);
        got.forEach((g, i) => { if (g.zone === 'hero') assert.ok(g.worst >= 4.5 || g.worst >= without[i].worst * 0.97, `hero “${g.text}” ${g.worst.toFixed(2)} vs ${without[i].worst.toFixed(2)} without the wash`); });
      } finally { await b.close(); }
    }
  });
}

// A keyboard's focus ring (2 px accent outline, 2 px out) on every button of the page must stay visible over the wash and the glow:
// 3:1 against what is drawn around the button (WCAG 1.4.11), measured with the rings hidden, on the brightest tint over white art.
test('every button’s focus ring keeps 3:1 against the wash and the glow beneath it', { skip }, async () => {
  for (const profile of [DESKTOP, PHONE]) {
    const b = await sheet(film(10, BRIGHT, { art: '#ffffff' }), profile);
    try {
      await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
      await b.waitFor(() => [...document.querySelectorAll('#title-content button')].filter((el) => el.getClientRects().length).length >= 2, { what: 'the page’s buttons' });
      await settled(b);
      const rings = await b.evaluate(() => [...document.querySelectorAll('#title-content button, #title-content a[href]')].filter((el) => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden').map((el) => {
        el.focus({ focusVisible: true });
        const cs = getComputedStyle(el), r = el.getBoundingClientRect(), off = parseFloat(cs.outlineOffset) || 0, w = parseFloat(cs.outlineWidth) || 0;
        const color = /rgba?\(([^)]*)\)/.exec(cs.outlineColor)[1].split(/[ ,/]+/).filter(Boolean).slice(0, 3).map(Number);
        el.blur();
        return { name: (el.getAttribute('aria-label') || el.textContent).trim().slice(0, 30), color, w, x: r.x - off - w, y: r.y - off - w, rw: r.width + 2 * (off + w), rh: r.height + 2 * (off + w), off };
      }).filter((r) => r.w > 0 && r.y > 0));
      assert.ok(rings.length >= 2, `the page’s buttons were found (${rings.length})`);
      const shot = await b.send('Page.captureScreenshot', { format: 'png' });
      const bad = await b.evaluate(async (data, list) => {
        const lin = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
        const L = (r, g, b) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
        const img = new Image(); img.src = `data:image/png;base64,${data}`; await img.decode();
        const s = img.width / innerWidth, c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
        const g = c.getContext('2d'); g.drawImage(img, 0, 0);
        return list.map((r) => {
          // the band the ring is drawn on: a strip above and one below the button, where nothing but the page's ground is
          let worst = Infinity; const t = L(...r.color);
          for (const y of [r.y, r.y + r.rh - r.w]) {
            const px = g.getImageData(Math.round(r.x * s), Math.round(y * s), Math.max(1, Math.round(r.rw * s)), Math.max(1, Math.round(r.w * s))).data;
            for (let i = 0; i < px.length; i += 4) { const v = L(px[i], px[i + 1], px[i + 2]); worst = Math.min(worst, (Math.max(t, v) + 0.05) / (Math.min(t, v) + 0.05)); }
          }
          return { name: r.name, worst };
        });
      }, shot.data, rings);
      assert.deepEqual(bad.filter((r) => r.worst < 3).map((r) => `${r.name} ${r.worst.toFixed(2)}`), [], 'focus rings under 3:1');
    } finally { await b.close(); }
  }
});

test('axe finds no serious or critical violation on a tinted title page (colour judged by the pixel test above: axe cannot read a gradient)', { skip: skip || (!AXE && 'no axe-core (set AXE_CORE)') }, async () => {
  const b = await sheet(film(9, BRIGHT));
  try {
    await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: 'the atmosphere' });
    await settled(b);
    await b.evaluate(fs.readFileSync(AXE, 'utf8'));
    const bad = await b.evaluate(async () => {
      const r = await axe.run(document.querySelector('#title-dialog'), { rules: { 'color-contrast': { enabled: false } } });
      return r.violations.filter((v) => ['serious', 'critical'].includes(v.impact)).map((v) => `${v.id} (${v.impact}): ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(', ')}`);
    });
    assert.deepEqual(bad, []);
  } finally { await b.close(); }
});

// Every rail, every card: each title page a person can open from Home gets its own atmosphere (or none), never another title's,
// and the page never throws. Two rails of tinted, grey, near-black, untinted and malformed-tint cards, each opened in turn.
test('every card of every rail opens a title page with its own atmosphere (or none), and no console error', { skip }, async () => {
  const tints = ['e0802a-3050a0-b03020-207040', GREY, '2b2b31-2b2b31-2b2b31-2b2b31', '', 'nope', '3be3e3-3be3e3-3be3e3-3be3e3'];
  const rows = [0, 1].map((r) => tints.map((t, i) => film(20 + r * 10 + i, t)));
  const all = rows.flat();
  const answers = { '/api/entertainment/recommendations': { hero: null, for_you: rows[0], explore: rows[1] } };
  for (const f of all) answers[`/api/entertainment/title/movie/${f.id}`] = f;
  const b = await launch({ ...DESKTOP, viewport: { width: 1280, height: 900 }, answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail').length >= 2 && document.querySelectorAll('#home-shelves .rail .card').length >= 12, { what: 'two rails' });
    for (const [n, f] of all.entries()) {
      await b.evaluate((i) => document.querySelectorAll('#home-shelves .rail .card')[i].scrollIntoView({ block: 'center', inline: 'center' }), n);
      await b.evaluate((i) => document.querySelectorAll('#home-shelves .rail .card')[i].click(), n);
      await b.waitFor((name) => document.querySelector('#title-dialog[open]') && document.querySelector('#title-dialog-heading')?.textContent.trim() === name, { what: `the sheet of ${f.id}` }, f.title);
      const ok = /^[0-9a-f]{6}(-[0-9a-f]{6}){3}$/.test(f.tint);
      if (ok) await b.waitFor(() => document.querySelector('#title-content.has-atmos'), { what: `the atmosphere of ${f.id}` });
      await settled(b);
      const l = await layer(b);
      assert.equal(/has-atmos/.test(l.cls), ok, `${f.id} (${JSON.stringify(f.tint)}): atmosphere iff a valid tint`);
      assert.equal(l.opacity, ok ? 1 : 0);
      if (ok) assert.deepEqual(l.a.map((v) => v.startsWith('rgb(')), [true, true, true, true]);
      else assert.doesNotMatch(l.style, /--a\d|--g:/, `${f.id}: none of the last title’s colours`);
      await b.evaluate(() => document.querySelector('#title-dialog').close());
      // Day 35 (CI-flake team; 1 of 3 on #464's tree, 2 of 3 on #473's scratch, "timed out ... waiting for the sheet of
      // tt0100023"): a close takes its entry off the history with history.back(), which lands a moment later. A click
      // before it landed opened the next sheet on that same entry, and the late Back then closed it (forced: Back 20 ms
      // late fails every sweep). The next card is opened once the close has landed, as a person's next tap would be.
      await b.waitFor(() => !document.querySelector('#title-dialog[open]') && !/[?&]title=/.test(location.hash), { what: `the sheet of ${f.id} closed` });
    }
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});
