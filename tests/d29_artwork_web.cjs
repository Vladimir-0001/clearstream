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
  append(...cs) { for (const c of cs) if (c != null) this.nodes.push(c); }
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
    const icon = () => new Node("svg"), hueFor = () => 1, TYPE_ICON = {};
    ${part('function posterEl(', 'function rating(')}
    this.h = h; this.artAttrs = artAttrs; this.posterEl = posterEl;`, ctx);
  return ctx;
}

const POSTER = 'https://images.metahub.space/poster/small/tt0133093/img';
const at = (u, w) => `/api/entertainment/art?u=${encodeURIComponent(u)}&w=${w}`;

test('a poster card and h()\'s plain pictures load direct, as before (round 4: strictly not slower)', () => {
  // Guard: round 3 sent every picture h() made through the NAS, and a cold Home's 2nd load lost ~300 ms on the hero
  // (docs/ARTWORK.md "Measured"). The lead: posters and small pictures stay direct until the NAS path is measured on
  // HTTP/2 (ROADMAP, day 30).
  const { h, posterEl } = page();
  const img = posterEl('The Matrix', POSTER, 'movie').find((n) => n.tag === 'img');
  assert.equal(img.getAttribute('src'), POSTER);
  for (const url of ['https://image.tmdb.org/t/p/w300/s1e1.jpg', '/api/media/3/thumbnail?v=1']) {
    assert.equal(h('img', { src: url }).getAttribute('src'), url, url);
  }
});

test('backdrops and logos come through the NAS: any outside picture artAttrs gets, Fanart.tv\'s too', () => {
  const { artAttrs } = page();
  for (const url of ['https://assets.fanart.tv/fanart/matrix-logo.png', 'https://images.metahub.space/background/medium/tt1/img',
    'http://images.metahub.space/x']) {
    assert.equal(artAttrs(url, '100vw').src, at(url, 1280), url);
  }
  assert.deepEqual({ ...artAttrs('/api/media/3/thumbnail?v=1', '100vw') }, { src: '/api/media/3/thumbnail?v=1' });
});

test('the press\'s waiting picture, also the video\'s poster, comes from the NAS', () => {
  const open = part('async function openPlayer(', '// The start\'s retry budget');
  assert.match(open, /if \(\/\^https\?:\/i\.test\(art\)\) art = `\/api\/entertainment\/art\?u=\$\{encodeURIComponent\(art\)\}&w=1280`;/);
});

test('the title page shows the logo over the name, which stays the heading\'s text for a reader and if the logo fails', () => {
  const header = part('h("h2", { id: "title-dialog-heading" }', 'metaLine(title)');
  // Day 33: through logoArt, a box that holds the name from the first frame (tests/d33_title_logos.cjs, tests/d30_area9.cjs).
  assert.match(header, /title\.logo \? logoArt\("title-logo", title\.logo, title\.title\) : title\.title/);
  assert.match(source, /const logoArt = \(cls, logo, name\) => \{\n  const img = h\("img", \{ alt: "", src: artAttrs\(logo\)\.src \}\)/);
  // The sticky bar takes the heading's text: the name is in it whether or not the logo has loaded.
  assert.match(source, /\$\("#title-bar-title"\)\.textContent = heading\.textContent;/);
});

test('an episode without a file of ours shows TMDB\'s picture of it', () => {
  assert.match(source, /const thumbUrl = have \? `\/api\/media\/\$\{have\.media\.id\}\/thumbnail\?v=\$\{encodeURIComponent\(have\.media\.mtime\)\}` : ep\.still;/);
});

test('only the administrator loads Connectors; a member\'s page never asks for it', () => {
  // Day 37 lean: Settings' page is system.js's (app.js imports it only when Settings opens).
  const settings = fs.readFileSync('app/static/system.js', 'utf8');
  assert.match(settings, /if \(state\.admin\) import\("\/static\/connectors\.js"\)/);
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
