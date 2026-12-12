'use strict';
// Day 34: the card glow (docs/UI.md "Day 34: the card glow"). The card you are on (hovered, or focused by keyboard or a TV
// remote, or pressed on a phone) lights ONE soft glow behind it in the poster's own edge colours (the server's `tint`
// field, app/arttint.py); the row stays calm. This renders Home in real Chrome and asserts on computed style and geometry,
// never on source text: the glow exists only on the active card, never moves a card, never sits over the poster or a
// word, is off for forced colours and more contrast, and does not animate under reduced motion.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_card_glow.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const art = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
const film = (n, colour, tint) => ({ id: `tt00000${n}`, kind: 'movie', title: `Film ${n}`, year: '1999', rating: '8.0', runtime: '100 min',
  description: 'A film.', poster: art(colour), backdrop: art(colour), genres: [], cast: [], directors: [], country: '', episodes: [], trailer: null,
  ...(tint ? { tint } : {}) });
const ROW = [film(10, '#cc3322', 'e0802a-3050a0-b03020-207040'), film(11, '#2233cc', '3050a0-6040a0-203070-402080'), film(12, '#33aa55', ''), film(13, '#222222', '404040-383838-303030-303030')];
const HOME = { hero: film(77, '#223344', '4060a0-4060a0-203050-203050'), for_you: ROW, explore: [] };
const ANSWERS = { '/api/entertainment/recommendations': HOME, '/api/library': { items: [], total: 0, page: 1, page_size: 100 } };

// Headless Chrome reports no hover; a laptop has a mouse (a phone has none, so the phone test leaves it off).
const MOUSE = ['--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4'];
async function home(viewport = { width: 1440, height: 900 }, mobile = false) {
  const b = await launch({ answers: ANSWERS, viewport, mobile, args: mobile ? [] : MOUSE });
  await b.open('#/home');
  await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card').length >= 4, { what: 'the row of cards' });
  await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'settled' });
  return b;
}
const glow = (b, nth) => b.evaluate((i) => {
  const card = document.querySelectorAll('#home-shelves .rail .card')[i];
  const s = getComputedStyle(card, '::before');
  return { content: s.content, display: s.content === 'none' ? 'none' : s.display, opacity: Number(s.opacity), shadow: s.boxShadow, z: s.zIndex, events: s.pointerEvents, position: s.position,
    c: [0, 1, 2, 3].map((i) => card.style.getPropertyValue(`--c${i}`)), cls: card.className };
}, nth);
const rects = (b) => b.evaluate(() => [...document.querySelectorAll('#home-shelves .rail .card')].map((c) => {
  const r = c.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map((v) => Math.round(v * 10) / 10).join(',');
}));
const mouse = (b, x, y) => b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
const centre = (b, nth) => b.evaluate((i) => {
  const r = document.querySelectorAll('#home-shelves .rail .card')[i].querySelector('.poster').getBoundingClientRect();
  return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
}, nth);

test('at rest no card has a glow; hovering one lights only that card, in its own colours, and no card moves', { skip }, async () => {
  const b = await home();
  try {
    const before = await rects(b);
    for (let i = 0; i < 4; i++) assert.equal((await glow(b, i)).display, 'none', `card ${i} at rest`);
    const at = await centre(b, 0);
    await mouse(b, at.x, at.y);
    await b.waitFor(() => Number(getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').opacity) > 0.79, { what: 'the glow faded in' });
    const on = await glow(b, 0);
    assert.equal(on.display, 'block');
    assert.ok(on.opacity > 0.75 && on.opacity <= 0.85, `subtle: opacity ${on.opacity}`);
    for (const rgb of ['224, 128, 42', '48, 80, 160', '176, 48, 32', '32, 112, 64']) assert.match(on.shadow, new RegExp(`rgb\\(${rgb}\\)`), `the corner ${rgb} of the poster blooms`);
    assert.ok(on.shadow.split('rgb(').length - 1 === 4, 'four corners, one soft gradient');
    assert.equal(on.z, '-1', 'behind the poster and the words');
    assert.equal(on.events, 'none');
    for (let i = 1; i < 4; i++) assert.equal((await glow(b, i)).display, 'none', `card ${i} stays calm`);
    assert.deepEqual(await rects(b), before, 'no layout shift: no card moved');
    await mouse(b, 2, 2);
    await b.waitFor(() => getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').display === 'none', { what: 'the glow gone again' });
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('a card without a tint (not read yet, or no colour) glows the neutral warm white when hovered', { skip }, async () => {
  const b = await home();
  try {
    assert.match((await glow(b, 2)).cls, /has-tint/);
    assert.equal((await glow(b, 2)).display, 'none', 'at rest it is calm like the others');
    const at = await centre(b, 2);
    await mouse(b, at.x, at.y);
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card')[2].matches(':hover'), { what: 'the pointer on it' });
    await b.waitFor(() => Number(getComputedStyle(document.querySelectorAll('#home-shelves .rail .card')[2], '::before').opacity) > 0.75, { what: 'the glow faded in' });
    const on = await glow(b, 2);
    assert.equal(on.display, 'block');
    assert.equal(on.shadow.split('rgb(140, 133, 125)').length - 1, 4, 'four corners of the neutral glow');
  } finally { await b.close(); }
});

test('the keyboard (and a TV remote) lights the focused card; its focus ring is unchanged', { skip }, async () => {
  const b = await home();
  try {
    await b.key('Tab');
    await b.evaluate(() => document.querySelector('#home-shelves .rail .card').focus());
    await b.waitFor(() => document.querySelector('#home-shelves .rail .card:focus-visible'), { what: 'a keyboard focus' });
    await b.waitFor(() => Number(getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').opacity) > 0.55, { what: 'the glow' });
    assert.equal((await glow(b, 0)).display, 'block');
    assert.equal((await glow(b, 1)).display, 'none');
    const ring = await b.evaluate(() => getComputedStyle(document.querySelector('#home-shelves .rail .card .poster')).boxShadow);
    assert.match(ring, /0px 0px 0px 4px/, 'the focus ring (the accent ring on the poster) is still drawn');
  } finally { await b.close(); }
});

test('forced colours and more contrast turn the glow off; reduced motion removes its fade', { skip }, async () => {
  const b = await home();
  try {
    const at = await centre(b, 0);
    await mouse(b, at.x, at.y);
    await b.waitFor(() => getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').display === 'block', { what: 'the glow' });
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-contrast', value: 'more' }] });
    await b.waitFor(() => getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').display === 'none', { what: 'more contrast: off' });
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'forced-colors', value: 'active' }] });
    await b.waitFor(() => getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').display === 'none', { what: 'forced colours: off' });
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    const t = await b.evaluate(() => getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').transitionDuration);
    assert.ok(t.split(',').every((v) => parseFloat(v) < 0.001), `no fade for reduced motion (${t})`);
    await b.send('Emulation.setEmulatedMedia', { features: [] });
    const fade = await b.evaluate(() => getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before').transitionDuration);
    assert.match(fade, /0\.25s/, 'about 250 ms otherwise');
  } finally { await b.close(); }
});

test('the glow never tints the poster or covers a word: it sits under both, and the row keeps its clip box', { skip }, async () => {
  const b = await home();
  try {
    const at = await centre(b, 1);
    await mouse(b, at.x, at.y);
    await b.waitFor(() => Number(getComputedStyle(document.querySelectorAll('#home-shelves .rail .card')[1], '::before').opacity) > 0.55, { what: 'the glow' });
    const look = await b.evaluate(() => {
      const card = document.querySelectorAll('#home-shelves .rail .card')[1];
      const poster = card.querySelector('.poster');
      const p = poster.getBoundingClientRect();
      const top = document.elementFromPoint(p.x + p.width / 2, p.y + p.height / 2);
      const head = document.querySelector('#home-shelves .shelf-head');
      const h = head.getBoundingClientRect();
      const over = document.elementFromPoint(h.x + 8, h.y + h.height / 2);
      return { posterOnTop: poster.contains(top) || card.contains(top), filter: getComputedStyle(poster).filter, headZ: getComputedStyle(head).zIndex,
        headOnTop: head.contains(over), isolation: getComputedStyle(card.closest('.rail')).isolation };
    });
    assert.equal(look.posterOnTop, true, 'the poster is what is under the pointer, not the glow');
    assert.equal(look.filter, 'none', 'the poster is not filtered or tinted');
    assert.equal(look.headOnTop, true, 'the heading is above the glow');
    assert.equal(look.isolation, 'isolate');
  } finally { await b.close(); }
});

test('phone: no glow at rest or on a plain scroll (no hover there), the pressed card lights', { skip }, async () => {
  const b = await home({ width: 390, height: 844 }, true);
  try {
    for (let i = 0; i < 4; i++) assert.equal((await glow(b, i)).display, 'none');
    const at = await centre(b, 0);
    await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: at.x, y: at.y, button: 'left', clickCount: 1 });
    await b.waitFor(() => { const s = getComputedStyle(document.querySelector('#home-shelves .rail .card'), '::before'); return s.content !== 'none' && s.display === 'block'; }, { what: 'the pressed card lit' });
    assert.equal((await glow(b, 1)).display, 'none');
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 2, y: 2 });
    await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 2, y: 2, button: 'left', clickCount: 1 });
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

// The glow's room is padding on every row (the row clips what overflows it) pulled back by negative margins, and that padding
// overlaps the row above, the heading, whatever follows. A tap there must still reach what you see: every point of every card.
for (const [name, viewport, mobile] of [['phone 390', { width: 390, height: 844 }, true], ['tablet 768', { width: 768, height: 1024 }, true],
  ['laptop 1024', { width: 1024, height: 700 }, false], ['desktop 1440', { width: 1440, height: 900 }, false]]) {
  test(`${name}: every point of every card hits that card, in every row, and the hero buttons and "See all" stay reachable`, { skip }, async () => {
    const b = await launch({ answers: { ...ANSWERS, '/api/entertainment/recommendations': { ...HOME, explore: ROW.map((f, i) => ({ ...f, id: `tt00009${i}` })) } },
      viewport, mobile, args: mobile ? [] : MOUSE });
    try {
      await b.open('#/home');
      await b.waitFor(() => document.querySelectorAll('#home-shelves .rail').length >= 2 && document.querySelectorAll('#home-shelves .rail .card').length >= 8, { what: 'two rows of cards' });
      await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'settled' });
      const missed = await b.evaluate(() => {
        const bad = [];
        const rails = [...document.querySelectorAll('#home-shelves .rail')].filter((r) => r.querySelector('.card'));
        for (const [ri, rail] of rails.entries()) {
          for (const [ci, card] of [...rail.querySelectorAll('.card')].entries()) {
            const unit = [...rail.children].find((el) => el.contains(card)); // the card and its own "more" button
            card.scrollIntoView({ block: 'center', inline: 'nearest' });
            const c = card.getBoundingClientRect();
            for (let y = Math.ceil(c.top) + 1; y < c.bottom - 1; y += 3) for (let x = Math.ceil(Math.max(c.left, 0)) + 1; x < Math.min(c.right, innerWidth) - 1; x += 20) {
              const e = document.elementFromPoint(x, y);
              if (!unit.contains(e)) bad.push(`row ${ri} card ${ci} at ${Math.round(x - c.left)},${Math.round(y - c.top)} of ${Math.round(c.width)}x${Math.round(c.height)} hits ${e?.className || e?.tagName}`);
            }
          }
        }
        for (const el of document.querySelectorAll('.hero-actions .btn, .hero-actions button, .shelf-link')) {
          el.scrollIntoView({ block: 'center' });
          const r = el.getBoundingClientRect();
          if (!r.width) continue;
          for (const [x, y] of [[r.left + r.width / 2, r.top + 4], [r.left + r.width / 2, r.bottom - 4], [r.left + r.width / 2, r.top + r.height / 2], [r.left + r.width * 0.25, r.top + r.height / 2], [r.left + r.width * 0.75, r.top + r.height / 2]]) {
            if (!el.contains(document.elementFromPoint(x, y))) bad.push(`${el.className} ${el.textContent.trim().slice(0, 10)} covered at ${Math.round(x - r.left)},${Math.round(y - r.top)}`);
          }
        }
        return bad.slice(0, 6);
      });
      assert.deepEqual(missed, []);
    } finally { await b.close(); }
  });
}

test('a tint that is not four hex colours is not used: the card gets the neutral glow and none of the bad text in its style', { skip }, async () => {
  const bad = ['a;b:c-a;b:c-a;b:c-a;b:c-abc', 'gghhii-112233-445566-778899', 'AABBCC-112233-445566-778899', 'aabbcc-112233-445566'];
  const rows = { ...HOME, for_you: bad.map((t, i) => film(30 + i, '#335577', t)) };
  const b = await launch({ answers: { ...ANSWERS, '/api/entertainment/recommendations': rows }, viewport: { width: 1440, height: 900 }, args: MOUSE });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card').length >= 4, { what: 'the cards' });
    const seen = await b.evaluate(() => [...document.querySelectorAll('#home-shelves .rail .card')].map((c) => [c.className, c.getAttribute('style')]));
    const neutral = [0, 1, 2, 3].map((i) => `--c${i}: #8c857d;`).join(' ');
    assert.deepEqual(seen, bad.map(() => ['card has-tint', neutral]), 'the neutral glow, nothing of the bad tint');
  } finally { await b.close(); }
});

// The row clips what overflows it, so the glow must be gone (or nearly) by the row's top edge, or it ends in a straight cut.
// A light tint (8c8c8c is the brightest grey glow() makes; a saturated tint can be brighter), hovered card, a strip of page above its poster: the
// brightness step between the two pixel rows either side of the row's top edge must be no bigger than the glow's own slope.
for (const [name, rowIndex, phone] of [['first row', 0, false], ['second row', 1, false], ['phone, pressed, second row', 1, true]]) {
  test(`the glow ends softly at the top of the row, not in a straight cut (${name}, light tint)`, { skip }, async () => {
    const white = '8c8c8c-8c8c8c-8c8c8c-8c8c8c';
    const rows = { hero: HOME.hero, for_you: [10, 11, 12, 13, 14].map((n) => film(n, '#cc3322', white)), explore: [20, 21, 22, 23, 24].map((n) => film(n, '#cc3322', white)) };
    const b = await launch({ answers: { ...ANSWERS, '/api/entertainment/recommendations': rows }, viewport: phone ? { width: 390, height: 844 } : { width: 1440, height: 900 },
      mobile: phone, args: phone ? [] : MOUSE });
    try {
      await b.open('#/home');
      await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card').length >= 10, { what: 'two rows' });
      const at = await b.evaluate((ri, ph) => {
        const rail = [...document.querySelectorAll('#home-shelves .rail')][ri];
        const card = rail.querySelectorAll('.card')[ph ? 1 : 3];
        card.scrollIntoView({ block: 'center' });
        const p = card.querySelector('.poster').getBoundingClientRect(), r = rail.getBoundingClientRect();
        return { x: p.x + p.width / 2, y: p.y + p.height / 2, left: p.left + 12, right: p.right - 12, railTop: r.top };
      }, rowIndex, phone);
      const card = phone ? 1 : 3;
      await mouse(b, 2, 450);
      await b.waitFor((ri, ci) => { const c = document.querySelectorAll('#home-shelves .rail')[ri].querySelectorAll('.card')[ci]; return !c.matches(':hover') && !c.matches(':active') && getComputedStyle(c, '::before').display === 'none' && !document.getAnimations().some((a) => a.playState === 'running'); }, { what: 'the glow out and the page at rest' }, rowIndex, card);
      const rest = await b.send('Page.captureScreenshot', { format: 'png' }); // the same page without the glow: the grain cancels out
      if (phone) await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: at.x, y: at.y, button: 'left', clickCount: 1 });
      else await mouse(b, at.x, at.y);
      await b.waitFor((ri, ci) => { const c = document.querySelectorAll('#home-shelves .rail')[ri].querySelectorAll('.card')[ci]; return Number(getComputedStyle(c, '::before').opacity) > 0.79 && (c.matches(':hover') || c.matches(':active')); }, { what: 'the glow in' }, rowIndex, card);
      await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running'), { what: 'the hover lift settled' });
      const lit = await b.send('Page.captureScreenshot', { format: 'png' });
      if (phone) await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 2, y: 450, button: 'left', clickCount: 1 });
      const step = await b.evaluate(async (a, z, at) => {
        const load = async (data) => {
          const img = new Image();
          img.src = `data:image/png;base64,${data}`;
          await img.decode();
          const c = document.createElement('canvas');
          c.width = img.width; c.height = img.height;
          const g = c.getContext('2d');
          g.drawImage(img, 0, 0);
          return g.getImageData(Math.round(at.left), Math.round(at.railTop) - 40, Math.round(at.right - at.left), 80).data;
        };
        const [r0, r1] = [await load(a), await load(z)];
        const w = Math.round(at.right - at.left);
        const lift = (y) => { let s = 0; for (let x = 0; x < w; x++) { const i = (y * w + x) * 4; s += (r1[i] + r1[i + 1] + r1[i + 2] - r0[i] - r0[i + 1] - r0[i + 2]) / 3; } return s / w; };
        const mid = 40; // the row's top edge, give or take the pixel it snaps to
        return { cut: Math.max(...[-2, -1, 0, 1, 2].map((d) => lift(mid + d) - lift(mid + d - 1))), above: lift(mid - 20), below: lift(mid + 20) };
      }, rest.data, lit.data, at);
      if (process.env.D34_DEBUG) console.log('D34', name, JSON.stringify(step));
      assert.ok(Math.abs(step.cut) < 2, `the glow ends in a straight cut at the row's top: ${JSON.stringify(step)}`);
    } finally { await b.close(); }
  });
}

test('phone: the row below keeps a few pixels clear of the row above, so larger text or zoom cannot bring a dead strip back', { skip }, async () => {
  for (const width of [320, 390, 641, 767]) { // 641-767 keep the phone's row spacing but had the wide padding: 2.4-3.0 px clear
    const b = await launch({ answers: { ...ANSWERS, '/api/entertainment/recommendations': { ...HOME, explore: ROW.map((f, i) => ({ ...f, id: `tt00009${i}` })) } },
      viewport: { width, height: 844 }, mobile: true });
    try {
      await b.open('#/home');
      await b.waitFor(() => document.querySelectorAll('#home-shelves .rail').length >= 2 && document.querySelectorAll('#home-shelves .rail .card').length >= 8, { what: 'two rows' });
      const room = await b.evaluate(() => {
        const rails = [...document.querySelectorAll('#home-shelves .rail')];
        return rails[1].getBoundingClientRect().top - rails[0].querySelector('.card').getBoundingClientRect().bottom;
      });
      assert.ok(room >= 6, `${width} px: the next row's box starts ${room} px below the card above (needs at least 6)`);
    } finally { await b.close(); }
  }
});
