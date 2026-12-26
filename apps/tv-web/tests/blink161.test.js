'use strict';
// Bugfinder #161: on a slow TV the titles blinked again and again after leaving the player. One exit draws Home up to
// three times (the library, the lists, the recommendations answer one by one), and each draw replaced every card: each
// poster went back to its name and faded in again, and the hero faded out and in. The whole TV app in tv_harness (no
// Chrome, a virtual clock): after an exit, a card that shows the same thing keeps its node (and so its loaded picture),
// the hero keeps its picture, and the focus stays on the card it was on. A card that changed is drawn again.
// Run: node --test tests/blink161.test.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { tv, film } = require('./tv_harness.js');

const START = 1_700_000_000_000;
const FILMS = Array.from({ length: 24 }, (_, i) => film(i + 1, 'Film ' + (i + 1),
  { key: 'k' + (i + 1), title: { id: 'tt' + (i + 1), title: 'Film ' + (i + 1), poster: '/art/p' + (i + 1) + '.jpg' } }));
const point = (id, position) => ({ media: { id, title: 'Film ' + id, kind: 'video', mtime: 1 }, position, duration: 7200,
  played_at: START / 1000 - id * 60, display: { title: 'Film ' + id, kind: 'movie', backdrop: '/art/b' + id + '.jpg' } });

// Every Home card by row and name, with its node and its picture's node (primitives out, nodes kept here).
function homeCards(t) {
  const out = new Map();
  for (const section of t.H.screens.home.rows.children) {
    for (const card of section.querySelectorAll('.card')) {
      out.set(section.getAttribute('data-row') + '/' + card.getAttribute('aria-label'), { card, pic: card.querySelector('img.art') });
    }
  }
  return out;
}
// How many of `before` are still on the screen as the same node, and how many were drawn again as a new one.
function compare(before, after) {
  let kept = 0, redrawn = 0, picsKept = 0;
  for (const [key, was] of before) {
    const now = after.get(key);
    if (!now) continue;
    if (now.card === was.card) kept++; else redrawn++;
    if (was.pic && now.pic === was.pic) picsKept++;
  }
  return { kept, redrawn, picsKept };
}

async function home(extra = {}) {
  const t = await tv({ library: FILMS, answers: { '/api/playback': [point(3, 1800), point(5, 600)] }, ...extra });
  await t.advance(2000);
  assert.equal(t.screen(), 'home');
  return t;
}

test('Back from the player: every unchanged Home card, its picture and the hero stay, focus stays put', async () => {
  const t = await home();
  await t.key('down');
  await t.key('right');
  await t.advance(1000);
  const before = homeCards(t);
  const focused = t.H.nav.current, heroPic = t.H.screens.home.hero.bg.firstChild;
  const label = focused.getAttribute('aria-label');
  assert.ok(before.size >= 20, `${before.size} cards on Home`);
  assert.ok(heroPic, 'the hero shows the focused card');

  await t.open(7);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  await t.advance(3000);
  await t.key('back');
  await t.advance(6000);
  assert.equal(t.screen(), 'home');
  const libraryLoads = t.asked(/^\/api\/library(\?|$)/).length;
  assert.ok(libraryLoads >= 2, `Home loaded again after the exit (${libraryLoads} library loads)`);

  const c = compare(before, homeCards(t));
  assert.equal(c.redrawn, 0, `${c.redrawn} unchanged cards drawn again (${c.kept} kept)`);
  assert.equal(c.kept, before.size);
  assert.equal(c.picsKept, [...before.values()].filter((x) => x.pic).length, 'every picture kept');
  assert.equal(t.H.nav.current === focused, true, 'the focus is on the same card');
  assert.equal(t.H.nav.current.getAttribute('aria-label'), label);
  assert.equal(t.H.screens.home.hero.bg.firstChild === heroPic, true, 'the hero kept its picture');
});

test('a later answer changes only what changed: a removed film goes, a moved resume point is drawn again', async () => {
  const t = await home();
  const before = homeCards(t);
  const home_ = t.H.screens.home;
  home_.resumeRows = [point(3, 2400), point(5, 600)]; // Film 3's point moved: its card's time left changes
  home_.render(home_.resumeRows, home_.watchlist, null);
  const after = homeCards(t);
  const moved = [...before.keys()].filter((k) => k.startsWith('continue/') && k.includes('Film 3'));
  assert.equal(moved.length, 1);
  assert.equal(after.get(moved[0]).card === before.get(moved[0]).card, false, 'the card that changed is new');
  const c = compare(before, after);
  assert.equal(c.redrawn, 1, `only Film 3's Continue card (${c.redrawn} redrawn)`);
  assert.equal(c.kept, before.size - 1);
  // Its OK is this draw's: it plays from the new point.
  const kept5 = [...after.entries()].find(([k]) => k.startsWith('continue/') && k.includes('Film 5'))[1].card;
  assert.equal(kept5._entry.resume === home_.resumeRows[1], true, 'a kept card carries this draw\'s entry');
});

test('a film taken off the library leaves Home, the rest stay', async () => {
  const t = await home();
  const before = homeCards(t);
  const home_ = t.H.screens.home;
  const gone = t.H.lib.items.find((it) => it.name === 'Film 20');
  t.H.lib.items.splice(t.H.lib.items.indexOf(gone), 1);
  home_.render(home_.resumeRows, home_.watchlist, null);
  const after = homeCards(t);
  assert.equal([...after.keys()].some((k) => /Film 20\b/.test(k)), false, 'Film 20 is gone');
  const c = compare(before, after);
  assert.equal(c.redrawn, 0);
  assert.equal([...after.values()].filter((x) => x.card.isConnected).length, after.size);
});

// With nothing to continue, Home opens on "New in your library" (this harness lays rows out flat: no Down to another
// row); right six times puts the focus on Film 7 there, where OK opens its title page.
async function onFilm7(t) {
  for (let i = 0; i < 6; i++) await t.key('right');
  await t.advance(1000);
  assert.equal(t.H.nav.current.getAttribute('aria-label'), 'Film 7 (2024)');
  return t.H.nav.current;
}

// Review (lead): a kept node must not keep its old title. The library now lists another title in Film 7's place that
// looks the same (same name and poster, another title id and file): the node stays, and OK opens the new title.
test('a card kept for the same look takes the new entry: OK opens the title it now stands for', async () => {
  const library = FILMS.slice();
  const t = await tv({ library, answers: { '/api/playback': [] } });
  await t.advance(2000);
  const focused = await onFilm7(t), was = focused._entry.lib;
  const now = film(999, 'Film 7', { key: 'k7-new', title: { id: 'tt999', title: 'Film 7', poster: '/art/p7.jpg' } });
  library.splice(library.indexOf(FILMS[6]), 1, now);
  t.H.screens.home.load(false);
  await t.advance(3000);
  assert.equal(t.H.lib.items.includes(now), true, 'the library loaded again');
  const cards = [...homeCards(t).values()].map((x) => x.card);
  assert.equal(cards.some((c) => c._entry && c._entry.lib === was), false, 'no card on Home still carries the old entry');
  assert.equal(t.H.nav.current === focused, true, 'the same node, focused');
  assert.equal(focused._entry.lib, now, 'it stands for the new title');
  await t.key('ok');
  await t.advance(1000);
  assert.equal(t.screen(), 'title');
  assert.equal(t.H.screens.title.entry.lib, now, 'OK opened the new title');
});

// Review (lead): a row that comes late (recommendations) leaves the focused card, its picture and its OK alone.
test('a late recommendations row: the focus and its OK stay on the same card', async () => {
  let late;
  const t = await home({ answers: { '/api/playback': [],
    '/api/entertainment/recommendations': () => new Promise((resolve) => { late = resolve; }) } });
  const focused = await onFilm7(t), entry = focused._entry, before = homeCards(t);
  assert.ok(late, 'the recommendations are still on their way');
  late({ personalized: true, for_you: [{ id: 'tt900', title: 'Late One', kind: 'movie', year: '2024' }], explore: [] });
  await t.advance(1000);
  const rows = t.H.screens.home.rows.children.map((s) => s.getAttribute('data-row'));
  assert.ok(rows.includes('foryou'), `the late row came (${rows})`);
  const c = compare(before, homeCards(t));
  assert.equal(c.redrawn, 0, `${c.redrawn} cards drawn again`);
  assert.equal(t.H.nav.current === focused, true, 'the focus stayed on its card');
  await t.key('ok');
  await t.advance(1000);
  assert.equal(t.screen(), 'title');
  assert.equal(t.H.screens.title.entry.lib, entry.lib, 'OK opened the focused title');
});

// Review (lead): many trips into the player and back leave Home the same size: no sections or cards piling up, and the
// cards' signatures don't grow. Each trip moves Film 7's point ~10 minutes on: its Continue card is drawn again ("85
// min left", "75"…) until the film is nearly done and the card leaves, so Home may shrink, never grow.
test('twenty trips to the player and back: Home holds the same nodes', async () => {
  const t = await home();
  const size = (el) => 1 + el.children.reduce((n, c) => n + size(c), 0);
  const sigs = () => [...homeCards(t).values()].reduce((n, x) => n + (x.card._sig || '').length, 0);
  let first = null;
  for (let i = 0; i < 20; i++) {
    await t.open(7);
    await t.answer();
    await t.manifest();
    await t.plays(600);
    await t.advance(3000);
    await t.key('back');
    await t.advance(6000);
    assert.equal(t.screen(), 'home');
    const now = { nodes: size(t.H.screens.home.el), sections: t.H.screens.home.rows.children.length, sigs: sigs() };
    if (!first) { first = now; continue; }
    assert.ok(now.nodes <= first.nodes, `trip ${i + 1}: ${now.nodes} nodes vs ${first.nodes}`);
    assert.equal(now.sections, first.sections, `trip ${i + 1}: sections`);
    assert.ok(now.sigs <= first.sigs + 4, `trip ${i + 1}: signatures ${now.sigs} vs ${first.sigs}`);
  }
});
