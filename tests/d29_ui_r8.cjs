'use strict';
// Day 29, UI round 8 (docs/UI.md "Day 29: round 8"): the round-7 judges' asks with real artwork, and the owner's dock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d29_ui_r8.cjs
// D29_APP / D29_HTML / D29_CSS: another app.js / index.html / styles.css (the code before this change).
// H  Home's phone hero: full-bleed, taller, no band behind the buttons; one genre line under the name
// D  the phone tab bar is a floating dock (inset, rounded, translucent, its own blur with a solid fallback), and the
//    page keeps clear of it
// P  a poster's ⋯ sits by its caption, off the poster's title art (a Continue card keeps its own)
// F  the title sheet takes focus itself on open: no ring on Close until the keyboard moves there
// T  the title page: the pickers at their own width, side by side; a toolbar with nothing to show takes no room;
//    bigger buttons and type on desktop (the one-season, nothing-here rows: tests/d3_sheet.cjs R8)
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
// The phone block that holds the tab bar and the hero (the 767 px one).
const phone = (() => {
  const at = css.indexOf('@media (max-width: 767px) {\n  :root {');
  assert.ok(at >= 0, 'the phone block');
  let depth = 0, i = css.indexOf('{', at);
  for (; i < css.length; i++) { if (css[i] === '{') depth++; else if (css[i] === '}' && --depth === 0) break; }
  return css.slice(at, i);
})();
const rule = (block, selector) => {
  const m = new RegExp(`\\n\\s*${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`).exec(block);
  return m ? m[1] : '';
};

class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = {}; this.kids = []; this.classes = new Set(); this.dataset = {}; this.listeners = {};
    this.style = { setProperty() {}, removeProperty() {} };
    this.classList = { add: (c) => this.classes.add(c), remove: (c) => this.classes.delete(c),
      toggle: (c, on) => (on ?? !this.classes.has(c)) ? this.classes.add(c) : this.classes.delete(c), contains: (c) => this.classes.has(c) };
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classes.add(c));
      else if (typeof v === 'function') this.listeners[k.replace(/^on/, '')] = [v];
      else this.attrs[k] = String(v);
    }
  }
  append(...kids) { for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) this.kids.push(typeof k === 'object' ? k : String(k)); }
  replaceChildren(...kids) { this.kids = []; this.append(...kids); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
  get textContent() { return this.kids.map((k) => (typeof k === 'string' ? k : k.textContent)).join(''); }
  all(pred) { const out = []; const walk = (e) => e.kids.forEach((k) => { if (typeof k !== 'string') { if (pred(k)) out.push(k); walk(k); } }); walk(this); return out; }
}
const h = (tag, attrs, ...kids) => { const e = new El(tag, attrs || {}); e.append(...kids); return e; };

function hero(title) {
  const node = h('section', { id: 'home-hero' });
  const ctx = vm.createContext({ h, icon: (n) => h('svg', { class: `icon-${n}` }), $: () => node, openTitle() {}, URLSearchParams,
    ownedTitles: async () => new Set(), savedKey: (t) => `${t.kind}/${t.id}`, artAttrs: (src) => ({ src }), dismissPick() {},
    toast() {}, watchButton: () => h('button', {}, 'My List') });
  vm.runInContext(`${between('function rating(', '\n}\n')}${between('function runLength(', '\n}\n')}${between('function metaLine(', '\n}\n')}
    ${source.includes('const glow = ') ? between('const glow = ', ');\n') : ''}
    ${between('function renderFeature(', '\n}\n')}this.renderFeature = renderFeature;`, ctx);
  ctx.renderFeature(title);
  return node;
}

test('H. Home\'s phone hero is full-bleed and taller, with no band behind its buttons, and one genre line', () => {
  const node = hero({ kind: 'movie', id: 'tt0099685', title: 'GoodFellas', genres: ['Biography', 'Crime', 'Drama', 'Thriller'] });
  const line = node.all((e) => e.classes.has('hero-genres'));
  assert.deepEqual(line.map((e) => e.textContent), ['Biography · Crime · Drama'], 'before: no line under the name; three at most');
  const kids = node.all((e) => e.classes.has('hero-content'))[0].kids.map((k) => k.tag ?? 'text');
  assert.equal(kids[1], 'p', 'right under the name');
  assert.deepEqual(hero({ kind: 'movie', id: 'tt2', title: 'Kilnfire' }).all((e) => e.classes.has('hero-genres')), [], 'guard: none without genres');
  const box = rule(phone, '.hero');
  assert.match(box, /height:clamp\(340px, 100vw, 430px\);/, 'taller, one fixed height');
  assert.match(box, /margin:4px 0 8px;/, 'edge to edge');
  assert.doesNotMatch(box, /border-radius/, 'no card corners');
  assert.doesNotMatch(rule(phone, '.hero-scrim'), /box-shadow/, 'no card border');
  assert.match(rule(phone, '.hero-art'), /mask-image:linear-gradient\(#0000, #000 14%, #000 58%, #0000\)/,
    'the art fades into the page at its foot (no band) and into the chips\' glow at its top (no hard line)');
  assert.match(rule(css, '.hero-genres'), /color:var\(--text-2\);/, 'a quiet line, on every screen');
});

test('D. the phone tab bar is a floating dock: inset, rounded, translucent with its own blur and a solid fallback', () => {
  const dock = rule(phone, '.tabbar');
  assert.match(dock, /inset:auto 12px calc\(12px \+ env\(safe-area-inset-bottom\)\);/, 'before: edge to edge, flush with the bottom');
  assert.match(dock, /border-radius:30px;/);
  assert.match(dock, /background:rgb\(26 26 30 \/ 0\.95\);/, 'a near-solid fill where blur is missing');
  assert.doesNotMatch(dock, /backdrop-filter/, 'no blur outside its @supports');
  // (0.8 after round 8's judges, 0.9 after round 10's: a row's text still showed through under the labels)
  assert.match(phone, /@supports \(backdrop-filter: blur\(1px\)\) \{\n\s+\.tabbar \{\n\s+background:rgb\(26 26 30 \/ 0\.9\);\n\s+backdrop-filter:blur\(20px\) saturate\(1\.5\);/);
  assert.match(phone, /--tabbar-h:72px;/, 'the room it takes, dock and float');
  assert.match(dock, /height:calc\(var\(--tabbar-h\) - 12px\);/, '60 px: 48 px targets inside its padding');
  assert.match(css, /#main \{[^}]*padding-bottom:calc\(var\(--tabbar-h\) \+ env\(safe-area-inset-bottom\)\);/, 'the last row clears it');
  // A soft pill on the active tab: since day 30's P0 one pill that glides (tests/d30_p0_season_dock.cjs G).
  assert.match(rule(phone, '.tabbar::before'), /background:rgb\(255 255 255 \/ 0\.12\);/, 'a soft pill on the active tab');
  // Guard: the app bar itself stays without blur (the full-width bar's 2.6x compositor cost, FRONTEND-PERFORMANCE.md).
  // Day 34 (the owner's glass top bar, UI.md "Day 34: the glass top bar"): exactly one exception, the `.appbar::before`
  // layer, the bar strip only (no mask, not the chips), inside the iOS-only @supports block (round 2: a taller blur everywhere
  // cost 2.5x compositor time), shown only once the page has scrolled (opacity 0 and hidden at rest).
  for (const [, sel, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g))
    if (/\.appbar\b/.test(sel) && sel.replace(/\/\*[\s\S]*?\*\//g, '').trim() !== '.appbar::before') assert.doesNotMatch(body, /^\s*(-webkit-)?backdrop-filter:/m, sel);
  const glass = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, sel, body]) => /\.appbar\b/.test(sel) && /^\s*backdrop-filter:/m.test(body));
  assert.equal(glass.length, 1, 'one blurred app-bar layer');
  const layers = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, sel]) => sel.replace(/\/\*[\s\S]*?\*\//g, '').trim() === '.appbar::before');
  assert.ok(layers.some(([, , body]) => /visibility:hidden;/.test(body)), 'hidden at rest: no filter is drawn until the page scrolls');
  assert.match(css, /@supports \(\(-webkit-backdrop-filter: blur\(1px\)\) and \(-webkit-touch-callout: none\)\) \{\n\s+@media \(max-width: 767px\) and \(orientation: portrait\) \{/, 'only on iOS/WebKit, phones in portrait');
  assert.match(glass[0][2], /height:var\(--appbar-h\);/, 'the bar strip only');
  assert.doesNotMatch(glass[0][2], /mask/, 'no mask on the blur');
});

test('P. a poster\'s ⋯ sits by its caption, off the poster\'s own title art; a Continue card keeps its own place', () => {
  assert.match(css, /\.has-menu:not\(\.continue-wrap\) \.card-more \{ top:auto; bottom:-6px; right:-10px; \}/, 'before: top right, on the art');
  assert.match(css, /\.has-menu:not\(\.continue-wrap\) \.card :is\(\.card-title, \.card-meta\) \{ padding-right:26px; \}/, 'its caption keeps clear');
  assert.match(css, /\.has-menu \.card-more \{\n\s+position:absolute; top: 0; right: 0;/, 'guard: a Continue card\'s ⋯ is where it was');
});

test('F. the title sheet takes focus itself on open: no ring on Close until the keyboard moves there', () => {
  assert.match(html, /<dialog id="title-dialog" class="sheet title-sheet" aria-labelledby="title-dialog-heading" tabindex="-1">/);
  assert.match(source, /if \(!dialog\.open\) \{ content\.replaceChildren\(\); dialog\.showModal\(\); dialog\.focus\(\); \}/,
    'before: showModal\'s own focus went to Close, which drew its ring');
  assert.match(css, /\n\.title-sheet:focus \{\n\s+outline:none;\n\}/, 'the sheet draws no ring of its own');
  assert.match(html, /<button class="icon-btn icon-btn-float dialog-close" type="button" data-close aria-label="Close">/, 'guard: Close is still a named button, next in Tab order');
});

test('T. the title page: pickers side by side at their own width; an empty toolbar takes no room; desktop is bigger', () => {
  // Day 37 (#537 r4): both columns may shrink by default (a long count line wraps on a phone, d37 E7); while the
  // Season picker shows its column is max-content again, so day 33's "Season keeps its words" still holds there.
  assert.match(css, /\.episode-toolbar \{ display:grid; grid-template-columns:repeat\(2,minmax\(0,max-content\)\); gap:10px; \}/, 'before: two halves, the filter floating mid-row (tests/d37_episode_sheet_browser.cjs E7 measures the wrap)');
  assert.match(css, /\.episode-toolbar:has\(> \.select-wrap:first-child:not\(\[hidden\]\)\) \{ grid-template-columns:max-content minmax\(0,max-content\); \}/, 'day 33: Season keeps its words, the status picker gives way (tests/d33_sheet_polish_browser.cjs measures it)');
  assert.match(css, /\.season-completion:empty, \.collection-episodes \.episode-toolbar:not\(:has\(> :not\(\[hidden\], :empty\)\)\) \{ display:none; \}/);
  assert.match(css, /\.collection-series-summary \{ font-size:var\(--fs-sm\); margin:0; \}/, 'before: 20 px under the count line');
  assert.match(css, /@media \(min-width:901px\) \{\n\s+\.title-headline \.btn \{ min-height:46px; padding-inline:20px; font-size:var\(--fs-base\); \}/);
  assert.match(source, /icon\("download"\), "Get episodes"\);/, 'no "…" a judge read as cut off');
});
