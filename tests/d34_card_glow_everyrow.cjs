'use strict';
// Day 34 P0: docs/UI.md "Day 34: the glow in every row". The glow sat behind every poster of its grid, so in a MIDDLE
// row of a grid (Movies, TV Shows, My List, Library, search results) the posters either side of the card and the rows
// above and below covered everything but the 16 px gutters; only the first row (nothing above) and the last (nothing
// below) showed their bloom. This renders every page that draws cards in real Chrome, hovers (or on a phone presses)
// one card in EVERY row, scrolled into view, and compares a screenshot with the pointer away to one with it on the
// card: the bloom has to be painted over the poster next to the card (not hidden behind it) and in the gap above it,
// and the words of the cards around it stay on top. Run: LANG=en_US.UTF-8 TZ=UTC node --test
// tests/d34_card_glow_everyrow.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const art = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
const TINT = 'e0802a-d03080-3080e0-30c070'; // four clearly different, clearly lit corners
const film = (n) => ({ id: `tt${String(n).padStart(7, '0')}`, kind: 'movie', title: `Film ${n}`, year: '1999', rating: '8.0', runtime: '100 min',
  description: 'A film.', poster: art('#1a1a1c'), backdrop: art('#1a1a1c'), genres: [], cast: [], directors: [], country: '', episodes: [], trailer: null, tint: TINT });
const films = (from, n) => Array.from({ length: n }, (_, i) => film(from + i));
const MOUSE = ['--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4'];
const HOME = { hero: film(77), for_you: films(100, 6), explore: films(200, 6) };
const ANSWERS = { '/api/entertainment/recommendations': HOME, '/api/library': { items: [], total: 0, page: 1, page_size: 100 },
  '/api/entertainment/catalog': { items: films(300, 26), has_more: false, total: 26, total_exact: true, errors: [], corrected: null } };

// Every `.card.has-tint` in the page, grouped by the row it stands in (its top edge), second card of each row first
// (it has a neighbour on each side on a laptop and one on the left on a phone).
const ROWS = `(() => {
  const cards = [...document.querySelectorAll('#home-shelves .card.has-tint, #browse-grid .card.has-tint')];
  const rows = new Map();
  for (const c of cards) { const top = Math.round(c.getBoundingClientRect().top + scrollY); (rows.get(top) || rows.set(top, []).get(top)).push(c); }
  return [...rows.values()];
})()`;
const rowCount = (b) => b.evaluate(`${ROWS}.length`);
const settled = (b) => b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'the page settled' });

async function glowInRow(b, ri, phone) {
  await settled(b);
  const place = () => b.evaluate(`(async () => { const row = ${ROWS}[${ri}], card = row[Math.min(1, row.length - 1)];
    card.scrollIntoView({ block: 'center', behavior: 'instant' });
    for (let k = 0; k < 4; k++) await new Promise((r) => requestAnimationFrame(r)); // layout and scroll anchoring have settled
    const r = card.querySelector('.poster').getBoundingClientRect();
    const box = (el) => { const q = el.querySelector('.poster').getBoundingClientRect(); return { l: q.left, r: q.right, t: q.top, b: q.bottom }; };
    const i = row.indexOf(card);
    return { x: r.x + r.width / 2, y: r.y + r.height / 2, p: box(card), left: i > 0 ? box(row[i - 1]) : null, right: i < row.length - 1 ? box(row[i + 1]) : null, i, title: card.getAttribute('aria-label') }; })()`);
  await place();
  const move = (x, y) => b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
  await move(2, 2);
  await b.waitFor(() => ![...document.querySelectorAll('.card.has-tint')].some((c) => c.matches(':hover') || c.matches(':active') || getComputedStyle(c, '::before').display !== 'none') && !document.getAnimations().some((a) => a.playState === 'running'), { what: 'the page at rest' });
  const rest = await b.send('Page.captureScreenshot', { format: 'png' });
  const pos = await place(); // where the card is now, to the pixel the screenshots share
  const litNow = (ri2) => {
    const rows = new Map(); for (const c of document.querySelectorAll('#home-shelves .card.has-tint, #browse-grid .card.has-tint')) { const top = Math.round(c.getBoundingClientRect().top + scrollY); (rows.get(top) || rows.set(top, []).get(top)).push(c); }
    return [...rows.values()][ri2].some((c) => (c.matches(':hover') || c.matches(':active')) && Number(getComputedStyle(c, '::before').opacity) > 0.79);
  };
  // A phone's press is a held mouse button; one the machine was too busy to paint in half a second is a long press to the
  // browser (it ends :active), so a press that is not lit by the time the picture is taken is let go and made again.
  // Day 35 (CI-flake team; #477's gate, "row 1: the lit card is raised", z-index auto, Movies grid on a phone at load 16):
  // the state was read from whichever card still matched :hover. A press that ended after the picture leaves the card
  // hovered with its glow fading out (display stays block and opacity starts at 0.8 for 250 ms, allow-discrete) while
  // its z-index is already auto, so the read looked lit but unraised. Forced (the press released on the card before the
  // read): 2 of 2 phone pages fail with CI's message. The read now counts only a card still in the state the CSS lights
  // (:active on a phone, :hover with a hovering mouse), and a press that ended is made again like one never lit.
  let lit, state;
  for (let attempt = 1; ; attempt++) {
    if (phone) await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: pos.x, y: pos.y, button: 'left', clickCount: 1 });
    else await move(pos.x, pos.y);
    try {
      await b.waitFor(litNow, { what: 'the glow in', timeout: phone ? 3000 : 15000 }, ri);
      await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running'), { what: 'the hover lift settled' });
      lit = await b.send('Page.captureScreenshot', { format: 'png' });
      state = await b.evaluate((ri2, phone2) => {
        const rows = new Map(); for (const c of document.querySelectorAll('#home-shelves .card.has-tint, #browse-grid .card.has-tint')) { const top = Math.round(c.getBoundingClientRect().top + scrollY); (rows.get(top) || rows.set(top, []).get(top)).push(c); }
        const row = [...rows.values()][ri2], on = row.find((c) => c.matches(phone2 ? ':active' : ':hover'));
        if (!on) return { held: false, hovered: row.some((c) => c.matches(':hover')) };
        const s = getComputedStyle(on, '::before');
        const z = (el) => { const c = getComputedStyle(el); return { position: c.position, z: c.zIndex }; };
        const others = [...document.querySelectorAll('.card.has-tint')].filter((c) => c !== on).slice(0, 40).map((c) => z(c.querySelector('.card-body')));
        return { held: true, display: s.display, opacity: Number(s.opacity), card: z(on), words: others };
      }, ri, phone);
      if (state.held && state.display === 'block' && state.opacity > 0.75) break;
      throw new Error(`the press let go of the card (${JSON.stringify(state)})`);
    } catch (e) {
      if (!phone || attempt === 3) throw e;
      await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 2, y: 2, button: 'left', clickCount: 1 });
      await move(2, 2);
    }
  }
  if (phone) await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 2, y: 2, button: 'left', clickCount: 1 });
  const measured = await b.evaluate(async (a, z, pos) => {
    const decode = async (data) => {
      const img = new Image(); img.src = `data:image/png;base64,${data}`; await img.decode();
      const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
      const g = c.getContext('2d'); g.drawImage(img, 0, 0); return g;
    };
    const [g0, g1] = [await decode(a), await decode(z)];
    const dpr = devicePixelRatio;
    // mean brightness the pointer added over a rectangle of the page
    const lift = (x0, y0, x1, y1) => {
      x0 = Math.max(0, Math.round(x0 * dpr)); y0 = Math.max(0, Math.round(y0 * dpr)); x1 = Math.min(g0.canvas.width, Math.round(x1 * dpr)); y1 = Math.min(g0.canvas.height, Math.round(y1 * dpr));
      if (x1 <= x0 || y1 <= y0) return null;
      const d0 = g0.getImageData(x0, y0, x1 - x0, y1 - y0).data, d1 = g1.getImageData(x0, y0, x1 - x0, y1 - y0).data;
      let s = 0; for (let i = 0; i < d0.length; i += 4) s += (d1[i] + d1[i + 1] + d1[i + 2] - d0[i] - d0[i + 1] - d0[i + 2]) / 3;
      return Math.round((s / (d0.length / 4)) * 10) / 10;
    };
    const p = pos.p, mid0 = p.t + 40, mid1 = p.b - 40;
    return {
      above: lift(p.l, p.t - 22, p.r, p.t - 4), // the gap over the poster: free page in every row
      beside_left: pos.left ? lift(pos.left.r - 10, mid0, pos.left.r - 1, mid1) : null, // ON the poster to the left
      beside_right: pos.right ? lift(pos.right.l + 1, mid0, pos.right.l + 10, mid1) : null,
    };
  }, rest.data, lit.data, pos);
  return { ...measured, ...state, title: pos.title };
}

for (const [page, route, viewport, phone] of [
  ['Home rows', '#/home', { width: 1440, height: 900 }, false],
  ['Movies grid', '#/movies', { width: 1440, height: 900 }, false],
  ['Movies grid, phone', '#/movies', { width: 390, height: 844 }, true],
  ['Home rows, phone', '#/home', { width: 390, height: 844 }, true],
]) {
  test(`${page}: a card in EVERY row blooms its glow over the posters beside it and the gap above it, words stay on top`, { skip }, async () => {
    const b = await launch({ answers: ANSWERS, viewport, mobile: phone, args: phone ? [] : MOUSE });
    try {
      await b.open(route);
      // Capture the page after the cold-launch canvas and boot screen have left.
      await b.waitFor(() => !document.querySelector('#boot, body > canvas[aria-hidden="true"]'), { what: 'launch overlay gone' });
      await b.waitFor(() => document.querySelectorAll('#home-shelves .card.has-tint, #browse-grid .card.has-tint').length >= 12, { what: 'the cards' });
      await settled(b);
      const n = await rowCount(b);
      assert.ok(n >= 2, `${page}: more than one row to compare (${n})`);
      const report = [];
      for (let ri = 0; ri < n; ri++) {
        const m = await glowInRow(b, ri, phone);
        report.push(`row ${ri} ${m.title}: ${JSON.stringify({ above: m.above, l: m.beside_left, r: m.beside_right })}`);
        assert.equal(m.display, 'block', `row ${ri}: the glow is shown`);
        assert.ok(m.opacity > 0.75, `row ${ri}: the glow is faded in (${m.opacity})`);
        assert.ok(m.above > 3, `row ${ri}: the gap above the poster is lit (${m.above}); ${report.join(' | ')}`);
        if (m.beside_left !== null) assert.ok(m.beside_left > 3, `row ${ri}: the poster to the left is lit, not hiding the glow (${m.beside_left}); ${report.join(' | ')}`);
        if (m.beside_right !== null) assert.ok(m.beside_right > 3, `row ${ri}: the poster to the right is lit, not hiding the glow (${m.beside_right}); ${report.join(' | ')}`);
        assert.notEqual(m.card.z, 'auto', `row ${ri}: the lit card is raised above its neighbours`);
        for (const w of m.words) assert.ok(w.position !== 'static' && (Number(w.z) || 0) > Number(m.card.z), `row ${ri}: every card's words stay above a neighbour's glow (${JSON.stringify(w)} vs ${m.card.z})`);
      }
    } finally { await b.close(); }
  });
}
