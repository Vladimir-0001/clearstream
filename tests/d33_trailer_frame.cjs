// Day 33 (owner: "can you do a pass on youtube previews on all platforms the preview looks ugly in its focus card huge
// border around the yt iframe"; docs/UI.md "Day 33: the trailer is its picture"). Before, Trailer opened a 480-960 px
// card with 24 px of padding around a 10 px-radius iframe, a heading above and a link below, and the iframe painted a
// white or black box until YouTube drew its first frame. Now the dialog is the 16:9 picture alone: it fills its frame edge
// to edge, has no card, border or padding, the title, × and link sit outside it, and the player stays clear (the title's
// backdrop shows behind it) until YouTube reports it is playing, then fades in.
// The whole real web app in headless Chrome (tests/sheet_browser.js), which refuses every request that isn't the app's own,
// so the player never loads: the test plays YouTube's part by posting the message its player posts (the iframe's
// "onStateChange" with state 1 = playing), from the frame's own window. No network. The browser tests skip without Chrome.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d33_trailer_frame.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0369339';
const YT = 'dQw4w9WgXcQ';
const BACKDROP = 'https://image.example/backdrop.jpg';
const TITLE = { id: ID, kind: 'movie', title: 'Collateral', year: '2004', description: 'A cab driver.', poster: null,
  backdrop: BACKDROP, rating: '', runtime: '', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false,
  trailer: `https://www.youtube.com/watch?v=${YT}`, episodes: [], disambiguator: null };
const SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 9"><rect width="16" height="9" fill="#246"/></svg>';
const ANSWERS = {
  [`/api/entertainment/title/movie/${ID}`]: TITLE,
  [`/api/entertainment/availability/movie/${ID}`]: { local: [], downloads: [], downloads_error: null, indexing: false,
    checked_at: 0 },
  '/api/entertainment/art': text(SVG, 'image/svg+xml'),
};
const TRAILER = '#title-dialog[open] .hero-actions > :last-child';

// Everything the tests read about the open trailer, in one page call.
const look = () => {
  const d = document.querySelector('dialog.trailer[open]'), f = d?.querySelector('iframe');
  if (!d || !f) return null;
  const box = (e) => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height, r: r.right, b: r.bottom }; };
  const cs = (e) => getComputedStyle(e);
  const frame = f.parentElement, body = d.firstElementChild;
  const edges = (e) => ['border', 'padding'].map((k) => ['Top', 'Right', 'Bottom', 'Left']
    .map((s) => parseFloat(cs(e)[k + s + (k === 'border' ? 'Width' : '')]))).flat();
  const probe = document.createElement('div');
  probe.style.borderRadius = 'var(--radius-lg)'; document.body.append(probe);
  const radius = cs(probe).borderTopLeftRadius; probe.remove();
  const out = [...d.querySelectorAll('h2, button, a')].map((e) => box(e));
  const fb = box(frame);
  return {
    dialog: box(d), frame: fb, iframe: box(f), body: box(body),
    edges: { dialog: edges(d), body: edges(body), frame: edges(frame), iframe: edges(f) },
    card: { background: cs(d).backgroundColor, shadow: cs(d).boxShadow, borderStyle: cs(d).borderTopStyle },
    radius: { frame: cs(frame).borderTopLeftRadius, wanted: radius, clipped: cs(frame).overflow },
    opacity: Number(cs(f).opacity), transition: cs(f).transitionDuration,
    outside: out.every((o) => o.b <= fb.y + 0.5 || o.y >= fb.b - 0.5), // title, × and link never over the player
    order: [...frame.children].map((c) => c.tagName.toLowerCase()), art: frame.querySelector('img')?.getAttribute('src'),
    src: f.src, frames: document.querySelectorAll('iframe').length,
    scripts: [...document.scripts].filter((s) => /google|youtube/.test(s.src)).length,
    // What the page behind is dimmed with. Chrome gives no computed style for ::backdrop, so the applied rule is read from the
    // parsed stylesheet (the rule that matches the open dialog), and its colour resolved by a probe.
    dim: (() => {
      const rule = [...document.styleSheets].flatMap((sh) => [...sh.cssRules]).find((r) => r.selectorText === '.trailer::backdrop');
      const q = document.createElement('i'); q.style.color = rule?.style.backgroundColor ?? 'transparent'; document.body.append(q);
      const c = cs(q).color; q.remove(); return c;
    })(),
    note: frame.querySelector('.trailer-note')?.textContent ?? null, link: d.querySelector('a')?.href ?? null,
    viewport: { w: innerWidth, h: innerHeight },
  };
};
const near = (a, b, what) => assert.ok(Math.abs(a - b) <= 1, `${what}: ${a} vs ${b}`);
// What YouTube's player posts to its page when it starts playing (its IFrame protocol), from the frame's own window.
const playing = () => {
  const f = document.querySelector('dialog.trailer iframe');
  dispatchEvent(new MessageEvent('message', { data: JSON.stringify({ event: 'onStateChange', info: 1, channel: 'widget', id: 1 }),
    source: f.contentWindow, origin: 'https://www.youtube-nocookie.com' }));
};
const open = async (b) => {
  await b.open(`#/title/movie/${ID}`);
  await b.waitFor(() => !!document.querySelector('#title-dialog[open] .hero-actions'), { what: 'the sheet' });
  await b.click(TRAILER);
  const got = await b.waitFor(look, { what: 'the trailer over the sheet' });
  await b.evaluate(`window.__look = ${look}`); // for the waits below, which run in the page
  return got;
};
const fills = (got, what) => {
  // The dialog IS the picture: the frame, the iframe and the dialog's own box all coincide (the card used to be 960x635
  // with the iframe 910x512 inside it), and the picture is 16:9.
  assert.ok(Math.abs(got.iframe.w / got.iframe.h - 16 / 9) < 0.02, `${what}: the player is 16:9, not ${got.iframe.w}x${got.iframe.h}`);
  for (const k of ['x', 'y', 'w', 'h']) near(got.iframe[k], got.frame[k], `${what}: the player fills its frame (${k})`);
  near(got.frame.x, got.dialog.x, `${what}: the frame is the dialog's left edge`);
  near(got.frame.w, got.dialog.w, `${what}: the frame is the dialog's whole width`);
  near(got.body.w, got.dialog.w, `${what}: nothing pads the dialog`);
  for (const [name, e] of Object.entries(got.edges)) assert.deepEqual(e, Array(8).fill(0), `${what}: ${name} has a border or padding ${e}`);
  assert.equal(got.card.borderStyle, 'none', `${what}: no card border`);
  assert.equal(got.card.shadow, 'none', `${what}: no card shadow`);
  assert.equal(got.card.background, 'rgba(0, 0, 0, 0)', `${what}: no card behind the player`);
  assert.equal(got.radius.frame, got.radius.wanted, `${what}: the picture has the sheet's corner radius`);
  assert.equal(got.radius.clipped, 'hidden', `${what}: the player is clipped to those corners`);
  assert.ok(got.outside, `${what}: the title, × and link are outside the player, never over it (YouTube's rules)`);
};

test('on a laptop the player fills its frame edge to edge: no card, border, padding or box around it', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    const got = await open(b);
    fills(got, 'laptop');
    assert.ok(got.frame.r <= got.viewport.w && got.frame.b <= got.viewport.h, 'the picture is whole on screen');
    // Nothing new is asked of anyone: one frame, YouTube's privacy-enhanced host, and no script from Google.
    // Lights down: the sheet's own heading and words must never show between the player's (before: 78% black, they did).
    assert.equal(got.dim, 'rgb(0, 0, 0)', 'the page behind the player is fully dark');
    assert.equal(got.frames, 1);
    assert.equal(got.scripts, 0, 'no YouTube script is loaded (the IFrame API script would call youtube.com)');
    const u = new URL(got.src);
    assert.equal(u.host, 'www.youtube-nocookie.com');
    assert.equal(u.searchParams.get('enablejsapi'), '1');
    assert.equal(u.searchParams.get('origin'), 'http://clearstream.test');
    assert.equal(u.searchParams.get('autoplay'), '1');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('on a phone, upright and sideways, the picture is the whole width that fits, with its corners', { skip }, async () => {
  for (const [name, viewport] of [['upright', { width: 390, height: 844 }], ['sideways', { width: 844, height: 390 }]]) {
    const b = await launch({ answers: ANSWERS, viewport, mobile: true });
    try {
      const got = await open(b);
      fills(got, name);
      assert.ok(got.frame.x >= 15 && got.frame.r <= viewport.width - 15, `${name}: ${got.frame.x}..${got.frame.r} keeps its 16 px gutters`);
      // Everything of it (title above, link below) is on screen, whole.
      assert.ok(got.dialog.y >= 0 && got.dialog.b <= viewport.height, `${name}: the dialog ${got.dialog.y}..${got.dialog.b} is on screen`);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  }
});

test('the player stays clear, the backdrop shows behind it, and it fades in only once YouTube says it is playing', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    const first = await open(b);
    // Behind the player, never in front of it (YouTube's rules): the backdrop first, the iframe after it.
    assert.deepEqual(first.order, ['img', 'iframe'], 'the backdrop sits behind the player');
    assert.match(first.art, /^\/api\/entertainment\/art\?/, 'the backdrop is the sheet\'s own (already downloaded) picture');
    assert.equal(first.opacity, 0, 'a player that has not started draws nothing (before: opacity 1, its white or black box showed)');
    // A message that is not YouTube's frame does nothing.
    await b.evaluate(() => dispatchEvent(new MessageEvent('message', { data: '{"info":1}', source: window })));
    await b.evaluate(() => dispatchEvent(new MessageEvent('message', { data: 'not json', source: document.querySelector('dialog.trailer iframe').contentWindow,
      origin: 'https://www.youtube-nocookie.com' })));
    await b.evaluate(() => dispatchEvent(new MessageEvent('message', { data: JSON.stringify({ event: 'infoDelivery', info: { playerState: 3 } }),
      source: document.querySelector('dialog.trailer iframe').contentWindow, origin: 'https://www.youtube-nocookie.com' })));
    assert.equal((await b.evaluate(look)).opacity, 0, 'someone else\'s message, junk and "buffering" show nothing');
    // Our frame's window but not YouTube's origin (a frame that navigated away, or a page that borrowed the window): ignored.
    await b.evaluate(() => dispatchEvent(new MessageEvent('message', { data: JSON.stringify({ event: 'onStateChange', info: 1 }),
      source: document.querySelector('dialog.trailer iframe').contentWindow, origin: 'https://evil.example' })));
    assert.equal(await b.evaluate(() => document.querySelector('.trailer-frame').classList.contains('is-playing')), false,
      'a "playing" message from another origin is not YouTube\'s');
    await b.evaluate(playing);
    const shown = await b.waitFor(() => { const l = __look(); return l.opacity === 1 && l; }, { what: 'the player fading in after "playing"' });
    assert.notEqual(shown.transition, '0s', 'it fades, it does not pop');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// What YouTube's player posts (its IFrame protocol), from the frame's own window.
const said = (m) => `(() => { const f = document.querySelector('dialog.trailer iframe');
  dispatchEvent(new MessageEvent('message', { data: ${JSON.stringify(JSON.stringify(m))}, source: f.contentWindow,
    origin: 'https://www.youtube-nocookie.com' })); })()`;
// Never an empty black box: the backdrop stays, with one calm line and the link to YouTube.
const calm = (got, what) => {
  assert.equal(got.frames, 0, `${what}: the dead player is gone (it could still be playing sound)`);
  assert.deepEqual(got.order, ['img', 'p'], `${what}: the backdrop stays, with the note over it`);
  assert.equal(got.note, 'The trailer didn’t start. You can watch it on YouTube.');
  assert.match(got.link, /youtube\.com\/watch/, `${what}: the link to YouTube is still there`);
  assert.equal(got.opacity, undefined);
};

test('a player that is alive but not playing is shown after 3.5 s, for its own button; it is never left hidden', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    const first = await open(b);
    assert.equal(first.opacity, 0);
    await b.evaluate(said({ event: 'onReady', info: null, channel: 'widget', id: 1 }));
    await new Promise((r) => setTimeout(r, 1500));
    assert.equal((await b.evaluate(look)).opacity, 0, 'still clear 1.5 s after it spoke');
    await b.waitFor(() => __look().opacity === 1, { what: 'the player shown after 3.5 s', timeout: 5000 });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('a player that never speaks (blocked, offline) leaves the backdrop with one calm line and the link, never a black box', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await open(b);
    await new Promise((r) => setTimeout(r, 3000));
    assert.equal((await b.evaluate(look)).frames, 1, 'still waiting at 3 s');
    await b.waitFor(() => !document.querySelector('dialog.trailer iframe'), { what: 'the silent player removed at 8 s', timeout: 9000 });
    const got = await b.evaluate(() => {
      const d = document.querySelector('dialog.trailer[open]'), f = d.querySelector('.trailer-frame');
      return { frames: document.querySelectorAll('iframe').length, order: [...f.children].map((c) => c.tagName.toLowerCase()),
        note: f.querySelector('.trailer-note')?.textContent, link: d.querySelector('a').href, box: f.getBoundingClientRect().height };
    });
    calm({ ...got, opacity: undefined }, 'silent');
    assert.ok(got.box > 200, 'the frame keeps its size');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('a player that reports an error (embedding off, video gone) is replaced at once by the same calm line', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await open(b);
    await b.evaluate(said({ event: 'onError', info: 101, channel: 'widget', id: 1 }));
    const got = await b.waitFor(() => {
      const d = document.querySelector('dialog.trailer[open]'), f = d?.querySelector('.trailer-frame');
      return f && !f.querySelector('iframe') && { frames: document.querySelectorAll('iframe').length,
        order: [...f.children].map((c) => c.tagName.toLowerCase()), note: f.querySelector('.trailer-note')?.textContent, link: d.querySelector('a').href };
    }, { what: 'the error replacing the player' });
    calm({ ...got, opacity: undefined }, 'error');
    // A later "playing" from the gone player changes nothing and breaks nothing.
    await b.evaluate(() => dispatchEvent(new MessageEvent('message', { data: '{"info":1}', source: window })));
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('with reduced motion the player is still clear until playing, then appears at once, with no fade', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    const first = await open(b);
    assert.equal(first.opacity, 0, 'clear until it plays, as without the setting');
    assert.ok(parseFloat(first.transition) < 0.001, `no fade: ${first.transition}`);
    await b.evaluate(playing);
    await b.waitFor(() => __look().opacity === 1, { what: 'the player shown' });
  } finally { await b.close(); }
});

test('closing the trailer ends its listener: a late message from the gone player does nothing and breaks nothing', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await open(b);
    await b.evaluate(() => { window.__gone = document.querySelector('dialog.trailer iframe').contentWindow; });
    await b.click('dialog.trailer[open] [aria-label="Close"]');
    await b.waitFor(() => !document.querySelector('dialog.trailer') && !document.querySelector('iframe'), { what: 'the player removed' });
    await b.evaluate(() => dispatchEvent(new MessageEvent('message', { data: '{"info":1}', source: window.__gone })));
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
