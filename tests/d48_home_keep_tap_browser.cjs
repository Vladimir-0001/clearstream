'use strict';
// Day 48 (#202): a tap on Home is kept when a row redraws under it (docs/HOME-PRESS.md "Day 48"). Real Chrome, the whole
// web app, every API answer canned. The redraw is forced at the exact moment through the app's own loadNewEpisodes with a
// fresh answer object, as a late answer does it: a copy of app/static with one line appended (window.__d48 = the module's
// answer cache and loadNewEpisodes); nothing else differs from the tree under test. D48_STATIC=<another app/static> runs
// the same cases on another tree (the fail-before run on the base).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d48_home_keep_tap_browser.cjs
//  a  the row redraws between press and release: the sheet opens (before: nothing opened, no message)
//  b  it redraws between release and click: the same
//  …-shift  the redraw puts a new card first, so another title sits under the finger: the aimed show opens
//  c-shift  the row moved just before the press: the card the person aimed at opens, not the one that slid under the finger
//  late  a row that moved a while ago: the tap opens what is shown (the rule is only for the last moment)
//  touch / key  the same with a finger (phone) and with Space on a focused card (desktop)
//  lost  a press that ends nowhere (released off the card) never freezes the row: the held redraw lands
const { test, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');
const { TRACE, READ, lines } = require('./press_trace.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const DESKTOP = { viewport: { width: 1280, height: 800 }, mobile: false };

// The tree under test, copied with the hook line.
const SRC = process.env.D48_STATIC || path.join(__dirname, '..', 'app', 'static');
let staticDir = null;
const hooked = () => {
  if (staticDir) return staticDir;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-d48-'));
  fs.cpSync(SRC, dir, { recursive: true });
  fs.appendFileSync(path.join(dir, 'app.js'), '\n;window.__d48 = { responses, loadNewEpisodes };\n');
  return (staticDir = dir);
};
after(() => staticDir && fs.rmSync(staticDir, { recursive: true, force: true }));

const media = (id, name) => ({ id, title: name, kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1e9 + id, rel_path: name, has_poster: false, browser_playable: true });
const pack = { title_id: 'tt0000100', title: 'Sandbox Farm', poster: null, backdrop: null, count: 6, season: 1, episode: 3, episode_title: 'Ep 3',
  media: media(103, 'S01E03.mp4'), words: '6 new episodes · S1 E3–E8', arrived_at: 1e9, in_continue: false };
const title = (id, name) => ({ kind: 'series', id, title: name, year: '2021', poster: null, backdrop: null, overview: '',
  episodes: [1, 2, 3, 4, 5, 6, 7, 8].map((n) => ({ season: 1, episode: n, title: `Ep ${n}`, released: '2021-01-01' })), seasons: [1] });
const answers = {
  '/api/follows/new?group=show': [pack], '/api/playback': [], '/api/playback/next-up': [],
  '/api/entertainment/title/series/tt0000100': title('tt0000100', 'Sandbox Farm'),
  '/api/entertainment/title/series/tt0000299': title('tt0000299', 'Inserted Show'),
};

// The forced redraw: the same answer as a fresh object (same), or with another show put first (shift).
const REDRAW = () => {
  window.__redraw = (shift) => {
    const root = document.querySelector('#new-shelf');
    let items = JSON.parse(JSON.stringify(root._shown));
    if (shift) items = [{ ...items[0], title_id: 'tt0000299', title: 'Inserted Show', media: { ...items[0].media, id: 299 } }, ...items];
    window.__traceMark(`redraw ${shift ? 'shift' : 'same'}`);
    window.__d48.responses.set('/api/follows/new?group=show', { data: items, at: Date.now() });
    return window.__d48.loadNewEpisodes().then(() => true);
  };
  return true;
};
// Home settled: the hero has drawn (its fold from the library redraws and moves the rows below it; a press made before
// that landed on the error row, not the card) and the first card held still for two frames.
const steady = (b) => b.waitFor(() => new Promise((resolve) => {
  const el = document.querySelector('#new-shelf .card');
  if (!el || !document.querySelector('#home-hero:not(.is-loading)')) return resolve(false);
  const box = () => JSON.stringify(el.getBoundingClientRect());
  const before = box();
  requestAnimationFrame(() => requestAnimationFrame(() => resolve(box() === before)));
}), { what: 'a steady first card' });
const sheet = (b, timeout = 6000) => b.waitFor(() => (document.querySelector('#title-dialog[open]') ? document.querySelector('#title-dialog').innerText : null),
  { what: 'the sheet', timeout });

// One press at the first card's centre: mouse, finger or Space, with the redraw forced at the case's moment.
async function press(b, { moment, shift = false, input = 'mouse', wait = 0 }) {
  const at = await b.evaluate(() => {
    const el = document.querySelector('#new-shelf .card');
    el.scrollIntoView({ block: 'center' });
    const r = el.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
  });
  if (moment === 'c') {
    await b.evaluate((s) => window.__redraw(s), shift);
    if (wait) await new Promise((r) => setTimeout(r, wait));
  }
  if (moment === 'b') await b.evaluate((s, type) => (document.addEventListener(type, () => { window.__redraw(s); }, { capture: true, once: true }), true), shift, input === 'key' ? 'keyup' : 'pointerup');
  const down = { mouse: () => b.send('Input.dispatchMouseEvent', { type: 'mousePressed', ...at, button: 'left', clickCount: 1 }),
    touch: () => b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [at] }),
    key: () => b.evaluate(() => (document.querySelector('#new-shelf .card').focus(), true)).then(() => b.send('Input.dispatchKeyEvent', { type: 'keyDown', key: ' ', code: 'Space', text: ' ', windowsVirtualKeyCode: 32 })) }[input];
  const up = { mouse: (p = at) => b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...p, button: 'left', clickCount: 1 }),
    touch: () => b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] }),
    key: () => b.send('Input.dispatchKeyEvent', { type: 'keyUp', key: ' ', code: 'Space', windowsVirtualKeyCode: 32 }) }[input];
  await down();
  if (moment === 'a' || moment === 'lost') await b.evaluate((s) => window.__redraw(s), shift);
  await (moment === 'lost' ? up({ x: 4, y: at.y }) : up());
}

async function run(view, opts, check) {
  const b = await launch({ ...view, answers, staticDir: hooked(), timeout: 30000 });
  try {
    await b.open('#/home');
    await b.evaluate(TRACE);
    await b.evaluate(REDRAW);
    await steady(b);
    if (opts.input === 'touch') await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await press(b, opts);
    await check(b);
    assert.deepEqual(await b.errors(), []);
  } catch (e) {
    console.log(`# trace (${opts.moment}${opts.shift ? '-shift' : ''} ${opts.input || 'mouse'}):\n${lines(await b.evaluate(READ).catch(() => null))}`);
    throw e;
  } finally { await b.close(); }
}
// The aimed show opened: its sheet, not the inserted one's.
const opensAimed = async (b) => {
  const text = await sheet(b);
  assert.match(text, /Sandbox Farm/, 'the sheet is the show the person aimed at');
  assert.doesNotMatch(text, /Inserted Show/, 'not the card that slid under the finger');
};

for (const [name, view] of [['phone', PHONE], ['desktop', DESKTOP]]) {
  for (const moment of ['a', 'b']) {
    test(`${moment} ${name}: a redraw ${moment === 'a' ? 'between press and release' : 'between release and click'} keeps the tap`, { skip },
      () => run(view, { moment }, opensAimed));
    test(`${moment}-shift ${name}: a new card put first ${moment === 'a' ? 'during the press' : 'at the release'}: the aimed show opens`, { skip },
      () => run(view, { moment, shift: true }, opensAimed));
  }
  test(`c-shift ${name}: the row moved just before the press: the card the person aimed at opens`, { skip },
    () => run(view, { moment: 'c', shift: true }, opensAimed));
}
test('late phone: a row that moved a while ago opens what is shown under the finger', { skip }, () => run(PHONE, { moment: 'c', shift: true, wait: 1200 }, async (b) => {
  assert.match(await sheet(b), /Inserted Show/, 'the card on screen for over a second is the one aimed at');
}));
for (const moment of ['a', 'b']) {
  test(`${moment} touch phone: a finger's tap is kept`, { skip }, () => run(PHONE, { moment, shift: true, input: 'touch' }, opensAimed));
  test(`${moment} key desktop: Space on a focused card is kept`, { skip }, () => run(DESKTOP, { moment, shift: true, input: 'key' }, opensAimed));
}
test('lost desktop: a press released off the card never freezes the row', { skip }, () => run(DESKTOP, { moment: 'lost', shift: true }, async (b) => {
  await b.waitFor(() => document.querySelectorAll('#new-shelf .card').length === 2, { what: 'the held redraw landed', timeout: 3000 });
  assert.equal(await b.evaluate(() => !!document.querySelector('#title-dialog[open]')), false, 'nothing opened');
}));
