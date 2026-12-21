'use strict';
// Day 29, UI round 6 (docs/UI.md "Day 29: round 6"). The blind judges: dark hero, one row above the fold, no category
// chips, an account switcher with no pictures ("a test build").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_ui_r6.cjs
// D29_APP / D29_HTML / D29_CSS: another app.js / index.html / styles.css to run these against (the code before).
// K  Home has category chips under the header, each a page the app already has (genres from GENRES)
// L  the hero shows the title's logo (artwork connectors) through our own origin; its name when there's none or it fails
// W  on phones the hero's own art glows around the card: the same file, no second request
// W2 the owner liked it: the title page glows with its own art down the sheet; Get & play's wait is a blurred wash
// A  each account has a generated picture (a colour and a face from its name), never a letter, never a request
// F  the phone hero is one fixed height under the chips, and an empty hero takes no room
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.env.D29_APP || 'app/static/app.js', 'utf8');
const html = fs.readFileSync(process.env.D29_HTML || 'app/static/index.html', 'utf8');
const css = fs.readFileSync(process.env.D29_CSS || 'app/static/styles.css', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  return source.slice(at, source.indexOf(to, at) + to.length);
};

class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = {}; this.kids = []; this.classes = new Set(); this.dataset = {}; this.listeners = {};
    this.props = {};
    this.style = { setProperty: (k, v) => { this.props[k] = String(v); }, removeProperty: (k) => { delete this.props[k]; } };
    this.classList = { add: (c) => this.classes.add(c), remove: (c) => this.classes.delete(c),
      toggle: (c, on) => (on ?? !this.classes.has(c)) ? this.classes.add(c) : this.classes.delete(c),
      contains: (c) => this.classes.has(c) };
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classes.add(c));
      else if (typeof v === 'function') this.listeners[k.replace(/^on/, '')] = [v];
      else this.attrs[k] = String(v);
    }
  }
  append(...kids) {
    for (const k of kids.flat()) {
      if (k === null || k === undefined || k === false) continue;
      if (typeof k === 'object') k.parent = this;
      this.kids.push(typeof k === 'object' ? k : String(k));
    }
  }
  replaceChildren(...kids) { this.kids = []; this.append(...kids); }
  replaceWith(...kids) { const p = this.parent, i = p.kids.indexOf(this); p.kids.splice(i, 1, ...kids); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
  fire(name) { (this.listeners[name] || []).forEach((fn) => fn({ target: this, currentTarget: this })); }
  get textContent() { return this.kids.map((k) => (typeof k === 'string' ? k : k.textContent)).join(''); }
  set textContent(v) { this.kids = [String(v)]; }
  all(pred) { const out = []; const walk = (e) => e.kids.forEach((k) => { if (typeof k !== 'string') { if (pred(k)) out.push(k); walk(k); } }); walk(this); return out; }
}
const h = (tag, attrs, ...kids) => { const e = new El(tag, attrs || {}); e.append(...kids); return e; };
const icon = (name) => h('svg', { class: 'icon', href: `#i-${name}` });

test('K. Home has category chips under the header; each opens a page the app already has', () => {
  const home = html.slice(html.indexOf('id="view-home"'), html.indexOf('id="home-hero"'));
  // Day 30 (area 6): genres only; TV Shows / Movies / My List are the phone's tab bar's (tests/d30_search_clarity.cjs).
  const nav = /<nav class="chips home-chips" aria-label="Genres">([\s\S]*?)<\/nav>/.exec(home);
  assert.ok(nav, 'before: no chips, only the hero under the header');
  const links = [...nav[1].matchAll(/<a class="chip" href="([^"]+)">([^<]+)<\/a>/g)].map((m) => [m[1], m[2]]);
  assert.ok(links.length >= 4);
  const genres = vm.runInNewContext(`${between('const GENRES = [', '];\n')}GENRES`);
  for (const [href, label] of links) {
    assert.equal(href, `#/movies?genre=${label}`, label);
    assert.ok(genres.includes(label), `${label} is a genre Browse filters by`);
  }
  // The desk's review: a 44 px touch target (42 px line + border), and room above for a focus ring.
  assert.match(css, /\n\.home-chips \.chip \{[^}]*line-height:42px;/, 'before: 36 px');
  assert.match(css, /\n {4}padding:4px 12px;/);
  // Phones and small tablets only: a laptop has the same pages in its top bar.
  assert.match(css, /\n\.home-chips\.chips(,\n\.hero-genres)? \{\n\s+display:none;\n\}/);
  assert.match(css, /@media \(max-width: 767px\) \{[\s\S]*?\n {2}\.home-chips\.chips \{\n\s+display:flex;/);
});

// `then`: a second feature drawn into the same hero afterwards (Not interested, a new pick).
function hero(title, then = null) {
  const node = h('section', { id: 'home-hero' });
  const ctx = vm.createContext({ h, icon, $: () => node, openTitle() {}, URLSearchParams,
    // Day 38: logoArt measures the logo on a canvas; this one is a white logo (a dark one is tests/d38_logo_tone_resume_art.cjs).
    document: { createElement: () => ({ getContext: () => ({ drawImage() {}, getImageData: () => ({ data: [255, 255, 255, 255] }) }) }) },
    ownedTitles: async () => new Set(), savedKey: (t) => `${t.kind}/${t.id}`,
    artAttrs: (u) => ({ src: `/api/entertainment/art?${new URLSearchParams({ u, w: 1280 })}` }), dismissPick() {}, toast() {}, watchButton: () => h('button', {}, 'My List') });
  vm.runInContext(`${between('function rating(', '\n}\n')}${between('function runLength(', '\n}\n')}${between('function metaLine(', '\n}\n')}
    ${source.includes('const glow = ') ? between('const glow = ', ');\n') : ''}
    ${source.includes('const logoArt = ') ? between('const logoArt = ', '\n};\n') : ''}
    ${between('function renderFeature(', '\n}\n')}this.renderFeature = renderFeature;`, ctx);
  ctx.renderFeature(title);
  if (then) {
    const art = node.all((e) => e.classes.has('hero-art'))[0];
    art.currentSrc = '/api/entertainment/art?u=a&w=828';
    art.fire('load');
    ctx.renderFeature(then);
  }
  return node;
}

test('L. the hero shows the title\'s logo through our own origin, named for screen readers; its name if it fails', () => {
  const logo = 'https://image.tmdb.org/t/p/original/abc.png';
  const node = hero({ kind: 'movie', id: 'tt1', title: 'Dune: Part Two', logo, backdrop: 'https://image.tmdb.org/t/p/w1280/b.jpg' });
  const h1 = node.all((e) => e.tag === 'h1')[0];
  const img = h1.all((e) => e.tag === 'img')[0];
  assert.ok(img, 'before: the name in type even when a logo was found');
  const box = h1.all((e) => e.classes.has('hero-logo'))[0];
  assert.ok(box && box.tag === 'span' && box.all((e) => e === img).length === 1, 'day 33: the logo lies in a box that holds the name');
  assert.equal(img.getAttribute('alt'), '', 'the name is the heading\'s text for a screen reader; the logo is its picture');
  const src = new URL(img.getAttribute('src'), 'https://nas.example');
  assert.equal(src.origin + src.pathname, 'https://nas.example/api/entertainment/art', 'our origin, never the art site');
  assert.equal(src.searchParams.get('u'), logo);
  assert.equal(src.searchParams.get('w'), '1280', 'the sheet\'s own URL (one download): the route makes a logo at 400/800 and serves this as 800');
  assert.equal(h1.textContent, 'Dune: Part Two', 'the name from the first frame');
  assert.ok(!box.classes.has('is-loaded'), 'the name is shown until the logo has loaded');
  img.onload();
  assert.ok(box.classes.has('is-loaded'), 'the logo has loaded: the name fades out');
  assert.equal(h1.textContent, 'Dune: Part Two', 'still the heading\'s text'); 
  // Guard: no logo, the name as before.
  const plain = hero({ kind: 'movie', id: 'tt2', title: 'Kilnfire' });
  assert.equal(plain.all((e) => e.tag === 'h1')[0].textContent, 'Kilnfire');
  assert.deepEqual(plain.all((e) => e.tag === 'h1')[0].all((e) => e.tag === 'img'), []);
});

test('W. on phones the hero\'s art glows around the card from the file already shown; never on loading, empty or pick-up', () => {
  const node = hero({ kind: 'movie', id: 'tt1', title: 'Kilnfire', backdrop: 'https://image.tmdb.org/t/p/w1280/b.jpg' });
  const art = node.all((e) => e.classes.has('hero-art'))[0];
  assert.equal(node.props['--glow'], undefined, 'nothing before the picture is there');
  art.currentSrc = '/api/entertainment/art?u=x&w=828';
  art.fire('load');
  assert.ok(art.classes.has('is-loaded'), 'the picture still fades in (as before)');
  assert.equal(node.props['--glow'], 'url("/api/entertainment/art?u=x&w=828")', 'before: no glow; now the same file');
  const rule = /\n {2}\.hero:not\(\[class\*="is-"\]\)::before \{([^}]*)\}/.exec(css);
  assert.ok(rule, 'only a shown feature glows (is-loading, is-empty, is-pickup never)');
  assert.match(rule[1], /background:var\(--glow\)/);
  assert.match(rule[1], /pointer-events:none/, 'the glow never takes a press');
  // The desk's review (#331): the next feature (Not interested, a new pick) never wears the last one's glow.
  const next = hero({ kind: 'movie', id: 'tt1', title: 'Kilnfire', backdrop: 'https://image.tmdb.org/t/p/w1280/a.jpg' },
    { kind: 'movie', id: 'tt2', title: 'Ronin' });
  assert.equal(next.props['--glow'], undefined, 'before: Kilnfire\'s blurred art behind Ronin, for good (Ronin has no art)');
});

test('W2. the title page glows with its own art down the sheet, never the last title\'s; Get & play\'s wait is a wash', () => {
  // The owner on round 6c: "the modern splash spillover gradients add depth". The same helper as Home's hero.
  const at = source.indexOf('const previous = content.querySelector(".title-art");');
  assert.ok(at > 0);
  const render = source.slice(at, source.indexOf('content.replaceChildren(', at));
  assert.match(render, /if \(art !== previous\) content\.style\.removeProperty\("--glow"\);/,
    'before: no glow; now a new title clears the last one\'s at once');
  const calls = [], art = { classList: { add: cls => calls.push(cls) } }, content = { contains: node => node === current };
  let current = null;
  vm.runInNewContext(render.slice(render.indexOf('if (art && art !== previous)')), {
    art, previous: null, content, glow: (parent, img) => calls.push(parent, img),
  });
  art._restore = () => {};
  art.onload();
  assert.deepEqual(calls, [], 'a pending sheet picture that arrives in the player starts no glow request');
  art._restore = null;
  current = {};
  art.onload();
  assert.deepEqual(calls, [], 'after Escape, a late load cannot paint over another title');
  current = art;
  art.onload();
  assert.deepEqual(calls, ['is-loaded', content, art]);
  const sheet = /\n#title-content::before \{([^}]*)\}/.exec(css);
  assert.ok(sheet, 'the sheet draws the glow behind its rows');
  assert.match(sheet[1], /background:var\(--glow\)/);
  assert.match(sheet[1], /z-index:-1;/, 'behind the rows and their text');
  assert.match(sheet[1], /pointer-events:none/);
  assert.match(css, /\n#title-content \{\n\s+position:relative;\n\s+isolation:isolate;/, 'inside the sheet, over its background');
  // Get & play's wait shows the art as a blurred wash; the stage where the video starts doesn't blur (a known WebKit
  // software-GL kit hold is at video start).
  assert.match(css, /\n\.is-preparing > \.prep-art \{[^}]*filter:blur\(/);
  // The desk's review: the wash stays at the stage's 0.35 and darker, so the 13 px line over it keeps its contrast.
  const wash = /\n\.is-preparing > \.prep-art \{([^}]*)\}/.exec(css)[1];
  assert.match(wash, /brightness\(0\.8\)/);
  assert.doesNotMatch(wash, /opacity/, 'before: 0.55, the line about 2.6:1 over a bright poster');
  assert.doesNotMatch(/\n\.prep-art \{([^}]*)\}/.exec(css)[1], /filter/, 'guard: the loading stage is unchanged');
});

function identity(storage) {
  const el = {};
  const $ = (sel) => (el[sel] ??= h('div', { id: sel }));
  // day 30: setIdentity puts the account's subtitle look on <html data-sub>
  const ctx = vm.createContext({ h, $, $$: () => [], icon, state: {}, JSON, localStorage: storage, document: { documentElement: { dataset: {} } },
    sessionGeneration: 1, pending: new Map(), // day 41 r4: a sign-in of another person starts a session
    switchAccount() {}, addAccount() {},
    api: () => { throw new Error('a picture asks the server nothing'); } });
  // (the code before had no avatar(): the test then fails on what the sheet shows, not on a missing function)
  vm.runInContext(`${between('function hueFor(', '\n}\n')}${source.includes('function avatar(') ? between('function avatar(', '\n}\n') : ''}
    ${between('function setIdentity(', '\n}\n')}${between('function accountTiles(', '\n}\n')}this.setIdentity = setIdentity;`, ctx);
  return { ctx, el };
}

test('A. each account has a generated picture from its name: no letter, the same on every screen, no request', () => {
  const { ctx, el } = identity({});
  ctx.setIdentity({ username: 'sam', csrf_token: 'x', admin: false, accounts: [{ username: 'maya', avatar: null }, { username: 'leo', avatar: null }] });
  const mine = el['#menu-avatar'].kids[0];
  assert.ok(mine?.classes?.has('av'), 'before: the first letter of the name');
  assert.equal(el['#menu-avatar'].textContent, '', 'no letter');
  const face = mine.all((e) => e.tag === 'svg')[0].getAttribute('href');
  assert.match(face, /^#i-face[0-3]$/);
  assert.ok(html.includes(`<symbol id="${face.slice(1)}"`), 'the face is in the sprite');
  const bar = el['.avatar-btn'].kids[0];
  assert.equal(bar.props['--hue'], mine.props['--hue'], 'the top bar shows the same picture');
  assert.equal(bar.all((e) => e.tag === 'svg')[0].getAttribute('href'), face);
  const rows = el['#menu-switch'].all((e) => e.tag === 'button');
  assert.deepEqual(rows.map((r) => r.textContent), ['maya', 'leo', 'Someone else…'], 'names only, as round 4 (and round 10 area 8\'s Someone else)');
  assert.ok(rows.every((r) => r.kids[0].classes.has('av')), 'each other account has its picture');
  // The same name always gets the same picture; different names get different colours here.
  const again = identity({});
  again.ctx.setIdentity({ username: 'maya', csrf_token: 'y', admin: false });
  assert.equal(again.el['#menu-avatar'].kids[0].props['--hue'], rows[0].kids[0].props['--hue']);
  assert.notEqual(rows[0].kids[0].props['--hue'], rows[1].kids[0].props['--hue']);
  for (let n = 0; n < 4; n++) assert.ok(html.includes(`<symbol id="i-face${n}"`), `face ${n}`);
  // The desk's review: four or more names wrap (a phone can't scroll back to an overflow on the left), and a long name
  // breaks inside its 76 px tile.
  assert.match(css, /\n#menu-switch:not\(:empty\),\n#login-accounts:not\(\[hidden\]\) \{\n\s+display:flex;\n\s+flex-wrap:wrap;/, 'before: one row, past the edges');
  assert.match(css, /\n#menu-switch \.menu-item,\n#login-accounts \.menu-item \{[^}]*overflow-wrap:anywhere;/);
});

test('F. the phone hero is one fixed height under the chips; an empty one takes no room', () => {
  const phone = /@media \(max-width: 767px\) \{[\s\S]*?\n {2}\.hero \{([^}]*)\}/.exec(css)?.[1] ?? '';
  // (round 8: full-bleed and taller, still one fixed height; tests/d29_ui_r8.cjs H)
  assert.match(phone, /\n\s+height:clamp\(340px, 100vw, 430px\);/, 'before: min(40vh, 340px) under a 300 px floor');
  assert.match(phone, /\n\s+min-height:0;/);
  // Only the name and the buttons over the art: the meta line sat on the faces (judges, round 6b).
  assert.match(css, /\n {2}\.hero-desc,\n {2}\.hero \.meta-row,\n {2}\.hero\.is-empty \{\n\s+display:none;/,
    'no blank card when nothing is featured');
});
