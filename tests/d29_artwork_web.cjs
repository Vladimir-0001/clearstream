'use strict';
// Day 29: artwork from our origin only, title logos and episode pictures, and Settings → Connectors
// (docs/ARTWORK.md "Day 29: our origin only", docs/SECURITY.md "Day 29: connectors").
// D29_APP / D29_CONNECTORS run the same tests against another source (the base, for fail-before).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(process.env.D29_APP || 'app/static/app.js', 'utf8');
const part = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)));

class El {
  constructor(tag) { this.tag = tag; this.nodeType = 1; this.attrs = {}; this.nodes = []; this.listeners = {}; this.value = ''; this.style = { setProperty() {} }; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  set className(v) { this.attrs.class = v; }
  get className() { return this.attrs.class ?? ''; }
  set textContent(v) { this.nodes = [String(v)]; }
  get textContent() { return this.nodes.map((n) => (typeof n === 'string' ? n : n.textContent)).join(''); }
  append(...cs) { for (const c of cs) if (c != null) { this.nodes.push(c); if (c instanceof El) c.parentNode = this; } }
  replaceWith(next) {
    const siblings = this.parentNode.nodes;
    siblings.splice(siblings.indexOf(this), 1, next);
    next.parentNode = this.parentNode;
    this.parentNode = null;
  }
  replaceChildren(...cs) { this.nodes = []; this.append(...cs); }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  fire(type, extra = {}) { for (const fn of this.listeners[type] ?? []) fn({ target: this, currentTarget: this, ...extra }); }
  get dataset() { return (this._dataset ??= {}); }
  get all() { return [this, ...this.nodes.filter((n) => typeof n !== 'string').flatMap((n) => n.all)]; }
  find(test) { return this.all.find(test); }
}
const document = { createElement: (tag) => new El(tag), createTextNode: (text) => text, images: [] };

function page() {
  const ctx = vm.createContext({ document, Node: El, URL, URLSearchParams, Set, WeakRef: undefined, globalThis: {} });
  ctx.globalThis.devicePixelRatio = 1;
  vm.runInContext(`${source.match(/^const artImages = .*;$/m)?.[0] || ''}
    ${part('function h(', '// Icons come from')}
    ${part('const ART_WIDTHS', 'const WIDE_CARD_SIZES')}
    const WIDE_CARD_SIZES = "(max-width: 600px) 75vw, 340px";
    const icon = (name) => h("svg", { name }), hueFor = () => 1, TYPE_ICON = {};
    ${part('function posterEl(', 'function rating(')}
    this.h = h; this.artAttrs = artAttrs; this.artSrc = artSrc; this.posterEl = posterEl;`, ctx);
  return ctx;
}

const POSTER = 'https://images.metahub.space/poster/small/tt0133093/img';
const at = (u, w) => `/api/entertainment/art?u=${encodeURIComponent(u)}&w=${w}`;

test('a poster card and an episode picture come through the NAS; h() leaves a src as it is', () => {
  // Day 38 (the owner: the screens talk to the LAN only; docs/ARTWORK.md "Day 38"): round 4 kept posters direct after
  // a cold Home's 2nd load lost ~300 ms when h() rewrote every picture. A miss is now streamed through, not a 307 hop,
  // and the cold Home was measured again before this (the table under "Day 38").
  const { h, posterEl, artSrc } = page();
  const img = posterEl('The Matrix', POSTER, 'movie').find((n) => n.tag === 'img');
  assert.equal(img.getAttribute('src'), at(POSTER, 1280));
  assert.equal(artSrc('https://image.tmdb.org/t/p/w300/s1e1.jpg'), at('https://image.tmdb.org/t/p/w300/s1e1.jpg', 1280));
  assert.equal(artSrc('https://image.tmdb.org/t/p/w1280/b.jpg', 480), at('https://image.tmdb.org/t/p/w1280/b.jpg', 480));
  for (const url of ['/api/media/3/thumbnail?v=1', null, undefined]) assert.equal(artSrc(url), url, String(url));
  for (const url of ['https://image.tmdb.org/t/p/w300/s1e1.jpg', '/api/media/3/thumbnail?v=1']) {
    assert.equal(h('img', { src: url }).getAttribute('src'), url, url);
  }
  assert.match(source, /: artSrc\(ep\.still\);/, 'an episode without a file of ours');
});

test('the rendered continuity card falls back from NAS backdrop to file poster, frame and film icon', () => {
  const ctx = page();
  ctx.resumeLeft = () => '15 min left';
  ctx.goBackButton = () => null; // #110: no fell_asleep here
  vm.runInContext(part('function continuitySurface(', 'async function loadContinue('), ctx);
  const backdrop = 'https://image.tmdb.org/t/p/w1280/resume.jpg';
  const card = ctx.continuitySurface({
    media: { id: 901, kind: 'video', has_poster: true, mtime: 1796680000 },
    display: { title: 'Resume Film', backdrop }, position: 300, duration: 1200,
  });
  const thumb = card.find((n) => n.className === 'continuity-thumb');
  const picture = () => thumb.find((n) => n.tag === 'img');
  const first = picture();
  assert.equal(first.getAttribute('src'), at(backdrop, 1280));
  assert.equal(first.getAttribute('sizes'), '128px');
  assert.deepEqual(first.getAttribute('srcset').split(/,\s*/), [480, 828, 1280, 1920].map((w) => at(backdrop, w) + ' ' + w + 'w'));
  first.fire('error');
  for (const src of ['/api/media/901/poster', '/api/media/901/thumbnail?v=1796680000']) {
    const img = picture();
    assert.equal(img.getAttribute('src'), src);
    assert.equal(img.getAttribute('srcset'), null);
    img.fire('error');
  }
  assert.equal(picture(), undefined);
  assert.equal(thumb.find((n) => n.tag === 'svg').getAttribute('name'), 'film');
  assert.equal(thumb.find((n) => n.className === 'resume-bar').nodes[0].style.width, '25%');
});

test('backdrops and logos come through the NAS: any outside picture artAttrs gets, Fanart.tv\'s too', () => {
  const { artAttrs } = page();
  for (const url of ['https://assets.fanart.tv/fanart/matrix-logo.png', 'https://images.metahub.space/background/medium/tt1/img',
    'http://images.metahub.space/x']) {
    assert.equal(artAttrs(url, '100vw').src, at(url, 1280), url);
  }
  assert.deepEqual({ ...artAttrs('/api/media/3/thumbnail?v=1', '100vw') }, { src: '/api/media/3/thumbnail?v=1' });
});

test('Play keeps the sheet image even while pending and uses NAS URLs without a matching sheet', async () => {
  const ctx = page();
  const selected = 'https://clearstream.test' + at(POSTER, 828);
  const image = { nodeType: 1, dataset: { src: POSTER }, currentSrc: selected };
  const sheet = { title: { backdrop: POSTER }, avail: {} };
  Object.assign(ctx, {
    state: {}, primeVideo() {}, localFor: () => null,
    $: selector => selector === '.title-art, .prep-art' ? image : null,
    downloadFor: () => ({ stream: { ready: true, media: { id: 1 } } }),
    openPlayer: (media, opener, series, options) => options.art,
  });
  vm.runInContext(part('async function pressPlay(', 'function renderTitle('), ctx);
  assert.equal(await ctx.pressPlay(sheet), image);
  image.currentSrc = '';
  assert.equal(await ctx.pressPlay(sheet), image);
  image.currentSrc = selected;
  sheet.title = { poster: POSTER + '/next' };
  assert.equal(await ctx.pressPlay(sheet), at(sheet.title.poster, 1280));
  sheet.title = { backdrop: '/art/local.jpg' };
  assert.equal(await ctx.pressPlay(sheet), '/art/local.jpg');
});

test('the title page shows the logo over the name, which stays the heading\'s text for a reader and if the logo fails', () => {
  const header = part('h("h2", { id: "title-dialog-heading" }', 'metaLine(title)');
  // Day 33: through logoArt, a box that holds the name from the first frame (tests/d33_title_logos.cjs, tests/d30_area9.cjs).
  assert.match(header, /title\.logo \? logoArt\("title-logo", title\.logo, title\.title\) : title\.title/);
  assert.match(source, /const logoArt = \(cls, logo, name\) => \{\n  const img = h\("img", \{ alt: "", crossorigin: "anonymous", src: artAttrs\(logo\)\.src \}\)/); // Day 38: crossorigin, to measure a dark logo
  // The sticky bar takes the heading's text: the name is in it whether or not the logo has loaded.
  assert.match(source, /\$\("#title-bar-title"\)\.textContent = heading\.textContent;/);
});

test('an episode without a file of ours shows TMDB\'s picture of it, through the NAS (day 38)', () => {
  assert.match(source, /const thumbUrl = have \? `\/api\/media\/\$\{have\.media\.id\}\/thumbnail\?v=\$\{encodeURIComponent\(have\.media\.mtime\)\}` : artSrc\(ep\.still\);/);
});

test('only the administrator loads Connectors; a member\'s page never asks for it', () => {
  // Day 37 lean: Settings' page is system.js's (app.js imports it only when Settings opens).
  const settings = fs.readFileSync('app/static/system.js', 'utf8');
  assert.match(settings, /if \(state\.admin && !state\.playerOnly\) import\("\/static\/connectors\.js"\)/);
  assert.equal((settings.match(/connectors\.js/g) || []).length, 2, 'one import, one comment');
  assert.doesNotMatch(source, /connectors\.js/, 'nothing in app.js loads it');
});

test('Connectors: keys are write-only, the box empties once sent, Test says the error kind', async () => {
  const file = process.env.D29_CONNECTORS || path.resolve('app/static/connectors.js');
  const { default: connectorsPanel } = await import(file);
  const h = page().h;
  const calls = [];
  const list = [{ name: 'tmdb', label: 'TMDB', use: 'Posters', enabled: true, ready: true, test: null,
    fields: [{ name: 'api_key', label: 'API key', set: true, last4: 'cdef' }] }];
  const api = async (p, opts = {}) => {
    calls.push([p, opts.method || 'GET', opts.json]);
    if (p.endsWith('/test')) return { ok: false, error: 'rejected' };
    return { connectors: list };
  };
  const panel = (_icon, title, ...children) => { const el = h('section', {}, title); el.append(...children); return el; };
  const root = connectorsPanel({ h, api, panel, toast: () => {} });
  await new Promise((r) => setTimeout(r, 0));
  const input = root.find((n) => n.tag === 'input' && n.attrs.type === 'password');
  assert.equal(input.attrs.placeholder, 'Set ••••cdef');
  assert.equal(input.value, '', 'the key itself never comes back');
  input.value = ' new-key-value ';
  root.find((n) => n.tag === 'button' && n.textContent === 'Replace').fire('click');
  assert.equal(input.value, '', 'emptied as soon as it is sent');
  await new Promise((r) => setTimeout(r, 0));
  // Day 31: the panel also loads the ways in (/api/admin/access), so the PUT is found, not counted.
  assert.deepEqual(calls.find((c) => c[1] === 'PUT'), ['/api/admin/connectors/tmdb', 'PUT', { fields: { api_key: 'new-key-value' } }]);
  const again = root.find((n) => n.tag === 'button' && n.textContent === 'Test');
  again.fire('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(calls.at(-1).slice(0, 2), ['/api/admin/connectors/tmdb/test', 'POST']);
  assert.ok(root.find((n) => n.attrs.role === 'status' && /refused this key/.test(n.textContent)));
});
