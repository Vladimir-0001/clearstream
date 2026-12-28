'use strict';
// Day 34 P0 review: raising the card you are on (so its glow shows over its neighbours, tests/d34_card_glow_everyrow.cjs) must not
// bury the buttons that live beside it in the same row: the × (Home's recommendation rows on a laptop, My List while editing)
// and the ⋯ menu (the same rows on a phone). They are siblings of the card inside `.card-wrap`; the card went to z-index 2 and
// every card's words to 3 while they stayed at 1, so a click on the × opened the title instead of hiding it, and a tap on the
// ⋯ landed on the caption. This clicks and taps them for real and checks what the server was asked.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_card_buttons.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const art = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
const TINT = 'e0802a-d03080-3080e0-30c070';
const id = (n) => `tt${String(n).padStart(7, '0')}`;
const film = (n) => ({ id: id(n), kind: 'movie', title: `Film ${n}`, year: '1999', rating: '8.0', runtime: '100 min',
  description: 'A film.', poster: art('#d8d8dc'), backdrop: art('#d8d8dc'), genres: [], cast: [], directors: [], country: '', episodes: [], trailer: null, tint: TINT });
const films = (from, n) => Array.from({ length: n }, (_, i) => film(from + i));
const MOUSE = ['--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4'];
const HOME = { hero: film(77), for_you: films(100, 6), explore: films(200, 6) };
const answers = (extra = {}) => ({
  '/api/entertainment/recommendations': HOME,
  ['/api/entertainment/recommendations/dismiss/movie/' + id(101)]: {},
  '/api/library': { items: [], total: 0, page: 1, page_size: 100 },
  ...extra,
});
const settled = (b) => b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'the page settled' });
const mouse = (b, type, x, y) => b.send('Input.dispatchMouseEvent', { type, x, y, button: type === 'mouseMoved' ? 'none' : 'left', clickCount: type === 'mouseMoved' ? 0 : 1 });
const click = async (b, x, y) => { await mouse(b, 'mouseMoved', x, y); await mouse(b, 'mousePressed', x, y); await mouse(b, 'mouseReleased', x, y); };

// Scroll the second card of a rail into the middle of the screen; the centre of `selector` inside its wrap, and what a pointer
// there would hit (the button, or the card's title).
const locate = (b, scope, selector) => b.evaluate(`(async () => {
  const wrap = [...document.querySelectorAll('${scope} .card-wrap')][1];
  wrap.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  for (let k = 0; k < 4; k++) await new Promise((r) => requestAnimationFrame(r));
  const card = wrap.querySelector('.card').getBoundingClientRect(), r = wrap.querySelector('${selector}').getBoundingClientRect();
  return { card: { x: card.x + card.width / 2, y: card.y + card.height / 2 }, x: r.x + r.width / 2, y: r.y + r.height / 2 };
})()`);
const hit = (b, scope, selector, x, y) => b.evaluate(`(() => { const el = document.elementFromPoint(${x}, ${y});
  return { button: !!el?.closest('.card-wrap ${selector}'), what: el ? el.tagName + '.' + el.className : null }; })()`);
const dismisses = (b) => b.requests.filter((r) => r.method === 'PUT' && r.path === `/api/entertainment/recommendations/dismiss/movie/${id(101)}`);

test('laptop: with the pointer on a recommended card, its × is the thing under the pointer, and a click hides the title and stays on Home', { skip }, async () => {
  const b = await launch({ answers: answers(), viewport: { width: 1440, height: 900 }, args: MOUSE });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .card-wrap .card-remove').length >= 6, { what: 'the rows' });
    await settled(b);
    const p = await locate(b, '#home-shelves', '.card-remove');
    await mouse(b, 'mouseMoved', p.card.x, p.card.y); // the card is raised and its glow is on
    await b.waitFor(() => [...document.querySelectorAll('.card.has-tint')].some((c) => c.matches(':hover') && Number(getComputedStyle(c, '::before').opacity) > 0.79), { what: 'the glow in' });
    await mouse(b, 'mouseMoved', p.x, p.y); // on the ×
    const over = await hit(b, '#home-shelves', '.card-remove', p.x, p.y);
    assert.ok(over.button, `the × is under the pointer, not what is behind it (${over.what})`);
    await b.waitFor(() => { const w = [...document.querySelectorAll('#home-shelves .card-wrap')][1]; return w.matches(':hover') && Number(getComputedStyle(w.querySelector('.card-remove')).opacity) > 0.95; }, { what: 'the × shown' });
    await click(b, p.x, p.y);
    await b.waitFor(() => document.body.textContent.includes('Hidden “Film 101”'), { what: 'the "Hidden" notice' });
    assert.equal(dismisses(b).length, 1, `one "not interested" PUT for the card (${JSON.stringify(b.requests.filter((r) => r.method !== 'GET').map((r) => `${r.method} ${r.path}`))})`);
    assert.match(await b.evaluate('location.hash'), /^#\/home/, 'still on Home, no title sheet opened');
  } finally { await b.close(); }
});

test('laptop: the keyboard-focused card does not hide its own × either', { skip }, async () => {
  const b = await launch({ answers: answers(), viewport: { width: 1440, height: 900 }, args: MOUSE });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .card-wrap .card-remove').length >= 6, { what: 'the rows' });
    await settled(b);
    const p = await locate(b, '#home-shelves', '.card-remove');
    await b.key('Tab'); // makes the next focus() a keyboard focus (:focus-visible)
    await b.evaluate(`[...document.querySelectorAll('#home-shelves .card-wrap')][1].querySelector('.card').focus()`);
    await b.waitFor(() => document.activeElement?.matches(':focus-visible') && document.activeElement.matches('.card'), { what: 'the card focused by keyboard' });
    const over = await hit(b, '#home-shelves', '.card-remove', p.x, p.y);
    assert.ok(over.button, `the focused card's × is clickable (${over.what})`);
  } finally { await b.close(); }
});

test('phone: the ⋯ on a recommended card is what a tap on it reaches, it opens the menu, and "Not interested" asks the server', { skip }, async () => {
  const b = await launch({ answers: answers(), viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .card-wrap .card-more').length >= 6, { what: 'the rows' });
    await settled(b);
    const p = await locate(b, '#home-shelves', '.card-more');
    const over = await hit(b, '#home-shelves', '.card-more', p.x, p.y);
    assert.ok(over.button, `the ⋯ is under a finger, not the caption behind it (${over.what})`);
    await click(b, p.x, p.y);
    await b.waitFor(() => !![...document.querySelectorAll('#home-shelves .card-wrap')][1].querySelector('.card-menu:not([hidden])'), { what: 'the menu open' });
    assert.match(await b.evaluate('location.hash'), /^#\/home/, 'the tap did not open the title');
    const item = await b.evaluate(`(() => { const r = [...document.querySelectorAll('#home-shelves .card-wrap')][1].querySelector('.card-menu .menu-item').getBoundingClientRect();
      const el = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return { x: r.x + r.width / 2, y: r.y + r.height / 2, on: !!el?.closest('.menu-item') }; })()`);
    assert.ok(item.on, 'the menu item is on top of the cards around it');
    // Bugfinder #265: a finger opens the menu without moving focus into it (a ring on "Not interested" after a touch).
    assert.equal(await b.evaluate(`!!document.activeElement?.closest('.card-menu')`), false, 'a tap leaves focus out of the menu');
    // #1111 r1: Esc from a hardware keyboard still closes the menu a tap opened, though focus isn't in it; then open it again.
    await b.key('Escape');
    await b.waitFor(() => ![...document.querySelectorAll('#home-shelves .card-wrap')][1].querySelector('.card-menu:not([hidden])'), { what: 'Esc closed the menu' });
    await click(b, p.x, p.y);
    await b.waitFor(() => !![...document.querySelectorAll('#home-shelves .card-wrap')][1].querySelector('.card-menu:not([hidden])'), { what: 'the menu open again' });
    await click(b, item.x, item.y);
    await b.waitFor(() => document.body.textContent.includes('Hidden “Film 101”'), { what: 'the "Hidden" notice' });
    assert.equal(dismisses(b).length, 1, 'one "not interested" PUT for the card');
  } finally { await b.close(); }
});

// Bugfinder #265: a finger meant for a card's title, landing by ⋯ while the row still moves, opened "Not interested" with its
// focus ring. A touch that goes down within moments of a scroll opens the title instead; the menu and the server stay untouched.
test('phone: a tap on ⋯ while the row is still scrolling opens the title, not the menu', { skip }, async () => {
  const b = await launch({ answers: answers(), viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .card-wrap .card-more').length >= 6, { what: 'the rows' });
    await settled(b);
    // The scroll, the finger and its click in one task, so no wait sits between them (a real momentum scroll's last frame).
    await b.evaluate(`(() => {
      const wrap = [...document.querySelectorAll('#home-shelves .card-wrap')][1], more = wrap.querySelector('.card-more');
      wrap.parentElement.dispatchEvent(new Event('scroll'));
      more.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
      more.dispatchEvent(new MouseEvent('click', { detail: 1, bubbles: true }));
    })()`);
    await b.waitFor(() => document.querySelector('#title-dialog')?.open && document.querySelector('#title-bar-title')?.textContent === 'Film 101', { what: 'the title sheet for the card' });
    const after = await b.evaluate(`(() => { const wrap = [...document.querySelectorAll('#home-shelves .card-wrap')][1];
      return { menu: !wrap.querySelector('.card-menu').hidden, expanded: wrap.querySelector('.card-more').getAttribute('aria-expanded') }; })()`);
    assert.deepEqual(after, { menu: false, expanded: 'false' }, 'the menu stayed shut');
    assert.equal(dismisses(b).length, 0, 'no "not interested" asked');
  } finally { await b.close(); }
});

test('laptop: My List while editing, the × of a hovered card removes it', { skip }, async () => {
  const saved = films(500, 8).map((t, i) => ({ ...t, added_at: 1700000000 - i }));
  const b = await launch({ answers: { '/api/entertainment/watchlist': saved, '/api/library': { items: [], total: 0, page: 1, page_size: 100 } }, viewport: { width: 1440, height: 900 }, args: MOUSE });
  try {
    await b.open('#/watchlist');
    await b.waitFor(() => document.querySelectorAll('#watchlist-grid .card-wrap').length >= 8, { what: 'the list' });
    await b.evaluate(`document.querySelector('#watchlist-edit').click()`);
    await b.waitFor(() => document.querySelector('#watchlist-grid').classList.contains('is-editing'), { what: 'edit mode' });
    await settled(b);
    const p = await locate(b, '#watchlist-grid', '.card-remove');
    await mouse(b, 'mouseMoved', p.card.x, p.card.y);
    await b.waitFor(() => [...document.querySelectorAll('.card.has-tint')].some((c) => c.matches(':hover') && Number(getComputedStyle(c, '::before').opacity) > 0.79), { what: 'the glow in' });
    await mouse(b, 'mouseMoved', p.x, p.y);
    const over = await hit(b, '#watchlist-grid', '.card-remove', p.x, p.y);
    assert.ok(over.button, `the × is under the pointer (${over.what})`);
    await click(b, p.x, p.y);
    await b.waitFor(() => document.querySelectorAll('#watchlist-grid .card-wrap').length === 7, { what: 'the card gone from the list' });
    const dels = b.requests.filter((r) => r.method === 'DELETE' && r.path.startsWith('/api/entertainment/watchlist/'));
    assert.equal(dels.length, 1, `one removal from My List (${JSON.stringify(b.requests.filter((r) => r.method !== 'GET').map((r) => `${r.method} ${r.path}`))})`);
  } finally { await b.close(); }
});
