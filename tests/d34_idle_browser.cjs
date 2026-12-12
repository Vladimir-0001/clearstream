'use strict';
// Day 34 (docs/IDLE.md): the idle screen, in real Chrome at 1920x1080. Home left alone eases into one title's art at a
// time with a quiet label of why it is there; the first key, a mouse move or a tap wakes it and Home is exactly as it
// was; OK opens the slide's title; reduced motion gives stills. Assertions are on the rendered page (computed style,
// focus, scroll, the hash), never on source text. The page's idle time is set short through its own storage switch
// ("clearstream.idle", the demo and test knob).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_idle_browser.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ART = (n) => `https://images.metahub.space/background/medium/tt000000${n}/img`;
const slide = (n, why, label, extra = {}) => ({ id: `tt000000${n}`, kind: 'movie', title: `Film ${n}`, year: '1999', genres: ['Drama'], backdrop: ART(n), logo: null,
  poster: null, tint: '112233-445566-778899-aabbcc', description: 'A film.', rating: '8.0', why, label, line: '', ...extra });
const SLIDES = [slide(1, 'continue', 'Pick up where you left off', { line: '50 min left' }), slide(2, 'popular', '#1 popular film'),
  slide(3, 'recommended', 'Recommended for you', { tint: '' }), slide(4, 'list', 'On your list')];
const svg = (c) => `<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080"><rect width="1920" height="1080" fill="${c}"/></svg>`;
const sheet = (s) => ({ ...s, runtime: '100 min', cast: [], directors: [], country: '', episodes: [], trailer: null, poster: null });
const ANSWERS = {
  '/api/entertainment/idle': { slides: SLIDES },
  '/api/entertainment/art': () => text(svg('#223344'), 'image/svg+xml'),
  ...Object.fromEntries(SLIDES.map((s) => [`/api/entertainment/title/movie/${s.id}`, sheet(s)])),
};
const MOUSE = ['--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4'];
const VIEW = { width: 1920, height: 1080 };
const STORE = { 'clearstream.idle': JSON.stringify({ seconds: 3, slide: 3000 }) };

async function homeAndIdle({ media, answers = ANSWERS } = {}) {
  const b = await launch({ answers, viewport: VIEW, storage: STORE, args: MOUSE });
  if (media) await b.send('Emulation.setEmulatedMedia', { features: media });
  await b.open('#/home');
  return b;
}
const idleOn = (b) => b.waitFor(() => document.querySelector('.idle.is-on .idle-slide.is-on'), { what: 'the idle screen showing a slide' });
const shown = (b) => b.evaluate(() => {
  const root = document.querySelector('.idle');
  const on = root?.querySelector('.idle-slide.is-on');
  return root && on && { why: root.dataset.why, title: root.dataset.title, label: on.querySelector('.idle-why').textContent, name: on.querySelector('.idle-name').textContent,
    line: on.querySelector('.idle-line')?.textContent ?? '', r0: on.style.getPropertyValue('--r0'), r3: on.style.getPropertyValue('--r3') };
});

test('nothing of the idle screen is asked for until Home has been left alone; then a slide arrives with its label and colours', { skip }, async () => {
  const b = await homeAndIdle();
  try {
    assert.equal(await b.evaluate(() => performance.getEntriesByType('resource').some((r) => /idle\.(js|css)/.test(r.name))), false, 'no idle file while the screen is in use');
    assert.equal(b.requests.some((r) => r.path === '/api/entertainment/idle'), false, 'no slides asked for while the screen is in use');
    await idleOn(b);
    const first = await shown(b);
    assert.deepEqual([first.why, first.title, first.label, first.name, first.line], ['continue', 'tt0000001', 'Pick up where you left off', 'Film 1', '50 min left']);
    assert.equal(first.r0, '17, 34, 51', "the poster's own corner colour, as r, g, b");
    assert.equal(first.r3, '170, 187, 204');
    const art = await b.evaluate(() => { const i = document.querySelector('.idle-slide.is-on .idle-art'); return { w: i.naturalWidth, src: i.getAttribute('src') }; });
    assert.ok(art.w > 0 && art.src.startsWith('/api/entertainment/art?u='), 'art comes through the server resizer (same origin)');
    assert.equal(await b.evaluate(() => getComputedStyle(document.querySelector('.idle-slide.is-on .idle-art')).animationName), 'idle-drift', 'a slow drift');
    // The next slide takes over by a crossfade, each with its own label.
    await b.waitFor(() => document.querySelector('.idle').dataset.why === 'popular' && document.querySelector('.idle-slide.is-on .idle-why')?.textContent === '#1 popular film',
      { what: 'the second slide', timeout: 20000 });
    await b.waitFor(() => document.querySelectorAll('.idle .idle-slide').length === 1, { what: 'the first slide removed after its fade' });
    await b.waitFor(() => document.querySelector('.idle').dataset.why === 'recommended', { what: 'the third slide', timeout: 20000 });
    await b.waitFor(() => document.querySelector('.idle-slide.is-on .idle-why')?.textContent === 'Recommended for you', { what: 'the third slide shown' });
    assert.equal((await shown(b)).r0, '', 'a title with no tint keeps the house colours');
    assert.equal(await b.evaluate(() => document.activeElement === document.body || !document.querySelector('.idle').contains(document.activeElement)), true, 'the idle screen takes no focus');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('art fails closed: only http(s) goes through the resizer and only a path on this origin is used as is; "//host", data: and javascript: are no art', { skip }, async () => {
  const b = await homeAndIdle();
  try {
    await idleOn(b);
    const got = await b.evaluate(() => ['https://images.metahub.space/x', 'HTTP://a/b?c=d', '/static/logo.png', '//evil.example/x.jpg', '/\\\\evil.example/x', 'data:image/svg+xml,<svg/>',
      'javascript:alert(1)', 'blob:https://a/b', '', null, 7].map((u) => ClearstreamIdle.art(u, 640)));
    assert.deepEqual(got, ['/api/entertainment/art?u=https%3A%2F%2Fimages.metahub.space%2Fx&w=640', '/api/entertainment/art?u=HTTP%3A%2F%2Fa%2Fb%3Fc%3Dd&w=640', '/static/logo.png',
      '', '', '', '', '', '', '', '']);
  } finally { await b.close(); }
});

test('the first key wakes it and Home is exactly as it was: scroll, focus, address; the key is not acted on', { skip }, async () => {
  const b = await homeAndIdle();
  try {
    await b.waitFor(() => document.activeElement?.id === 'main', { what: 'Home to have settled (the app puts focus on the page)' });
    await b.evaluate(() => {
      document.body.style.minHeight = '3000px';
      window.scrollTo(0, 240);
      window.__keys = [];
      document.addEventListener('keydown', (e) => window.__keys.push(e.key));
      const probe = document.createElement('button');
      probe.id = 'probe'; probe.textContent = 'probe'; document.body.prepend(probe);
      probe.focus({ preventScroll: true });
    });
    const before = await b.evaluate(() => ({ hash: location.hash, y: Math.round(scrollY), focus: document.activeElement.id }));
    assert.ok(before.focus === 'probe' && before.y > 200, `set up: ${before.focus} at ${before.y}`);
    await idleOn(b);
    await b.key('ArrowDown');
    await b.waitFor(() => !document.querySelector('.idle'), { what: 'the idle screen gone' });
    const after = await b.evaluate(() => ({ hash: location.hash, y: Math.round(scrollY), focus: document.activeElement.id, keys: window.__keys,
      dialog: !!document.querySelector('dialog[open]') }));
    assert.deepEqual({ hash: after.hash, y: after.y, focus: after.focus }, before, 'Home as it was');
    assert.deepEqual(after.keys, [], 'the waking key reached nothing underneath');
    assert.equal(after.dialog, false);
    await b.key('ArrowDown');
    assert.deepEqual(await b.evaluate(() => window.__keys), ['ArrowDown'], 'the next key works as usual');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('OK opens the title on screen; a mouse move wakes it without opening anything', { skip }, async () => {
  const b = await homeAndIdle();
  try {
    await idleOn(b);
    await b.waitFor(() => document.querySelector('.idle').dataset.why === 'popular', { what: 'the second slide', timeout: 20000 });
    await b.key('Enter');
    await b.waitFor(() => !document.querySelector('.idle') && document.querySelector('#title-dialog[open]'), { what: 'the title sheet' });
    assert.equal(await b.evaluate(() => document.querySelector('#title-bar-title').textContent), 'Film 2', 'the title that was on screen');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
  const c = await homeAndIdle();
  try {
    await idleOn(c);
    await c.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 300, y: 300 }); // the first reading only places the pointer
    await c.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 700, y: 500 });
    await c.waitFor(() => !document.querySelector('.idle'), { what: 'the idle screen gone after the mouse moved' });
    assert.equal(await c.evaluate(() => !!document.querySelector('dialog[open]')), false, 'nothing opened');
  } finally { await c.close(); }
});

test('reduced motion: slowly changing stills, no drift, no rise', { skip }, async () => {
  const b = await homeAndIdle({ media: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
  try {
    await idleOn(b);
    const look = await b.evaluate(() => {
      const on = document.querySelector('.idle-slide.is-on');
      const art = getComputedStyle(on.querySelector('.idle-art')), text = getComputedStyle(on.querySelector('.idle-text'));
      return { still: document.querySelector('.idle').classList.contains('is-still'), anim: art.animationName, text: Number(text.opacity), rise: text.transform, fade: document.querySelector('.idle').style.getPropertyValue('--idle-fade') };
    });
    assert.equal(look.still, true);
    assert.equal(look.anim, 'none', 'no drift');
    assert.equal(look.text, 1);
    assert.ok(look.rise === 'none' || look.rise === 'matrix(1, 0, 0, 1, 0, 0)', `no rise: ${look.rise}`);
    assert.equal(look.fade, '600ms', 'a brief dissolve');
    await b.waitFor(() => document.querySelector('.idle').dataset.why === 'popular', { what: 'a still replaced by the next', timeout: 25000 });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('it only ever rests on Home: not on another screen, and not when switched off', { skip }, async () => {
  const away = await launch({ answers: ANSWERS, viewport: VIEW, storage: STORE, args: MOUSE });
  const off = await launch({ answers: ANSWERS, viewport: VIEW, storage: { 'clearstream.idle': JSON.stringify({ seconds: 3, off: true }) }, args: MOUSE });
  try {
    await Promise.all([away.open('#/library'), off.open('#/home')]);
    // Two full idle periods pass; a tick that was allowed to ask would have asked by then.
    await new Promise((r) => setTimeout(r, 7000));
    for (const b of [away, off]) {
      assert.equal(b.requests.some((r) => r.path === '/api/entertainment/idle'), false);
      assert.equal(await b.evaluate(() => !!document.querySelector('.idle')), false);
    }
  } finally { await Promise.all([away.close(), off.close()]); }
});

test('Settings has the idle screen switch (this device): off keeps the screen from coming, on brings it back, no reload', { skip }, async () => {
  const b = await homeAndIdle();
  const hash = (to) => b.evaluate((h) => { location.hash = h; }, to);
  const stored = () => b.evaluate(() => JSON.parse(localStorage.getItem('clearstream.idle')));
  try {
    await idleOn(b);
    await b.key('ArrowDown');
    await b.waitFor(() => !document.querySelector('.idle'), { what: 'the idle screen gone' });
    await hash('#/settings');
    await b.waitFor(() => document.querySelector('#idle-screen-toggle'), { what: 'the switch in Settings' });
    assert.equal(await b.evaluate(() => document.querySelector('#idle-screen-toggle').checked), true, 'on by default');
    await b.evaluate(() => document.querySelector('#idle-screen-toggle').click());
    assert.deepEqual(await stored(), { seconds: 3, slide: 3000, off: true }, 'the other knobs are kept');
    await hash('#/home');
    await new Promise((r) => setTimeout(r, 7000)); // two idle periods: a screen that was allowed would have come
    assert.equal(await b.evaluate(() => !!document.querySelector('.idle')), false, 'switched off without a reload');
    await hash('#/settings');
    await b.waitFor(() => document.querySelector('#idle-screen-toggle'), { what: 'the switch again' });
    assert.equal(await b.evaluate(() => document.querySelector('#idle-screen-toggle').checked), false, 'it shows what this device chose');
    await b.evaluate(() => document.querySelector('#idle-screen-toggle').click());
    assert.deepEqual(await stored(), { seconds: 3, slide: 3000 });
    await hash('#/home');
    await idleOn(b);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
