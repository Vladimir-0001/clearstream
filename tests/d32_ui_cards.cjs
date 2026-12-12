'use strict';
// Day 32 (user team P2-5): a title without a poster printed its name twice ("X | X", "Dune: 10 Part Epic | Series"):
// once on the fallback tile, once in the card's caption. The tile is now the hue and the type's icon only.
// Run: node --test tests/d32_ui_cards.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.env.UI_SOURCE || 'app/static/app.js', 'utf8');
const fn = (name) => { const at = source.indexOf(`function ${name}(`); return source.slice(at, source.indexOf('\n}\n', at) + 3); };

test('a card whose poster is missing draws the tile without the title text', () => {
  const made = [];
  const node = (tag, props = {}, ...children) => {
    const n = { tag, props, children, style: { setProperty() {} }, append(...c) { this.children.push(...c); }, addEventListener() {} };
    made.push(n);
    return n;
  };
  const ctx = vm.createContext({ h: node, icon: (name) => node('svg', { name }), TYPE_ICON: { movie: 'film' }, hueFor: () => 10 });
  vm.runInContext(`${fn('posterEl')}; this.posterEl = posterEl;`, ctx);
  const poster = ctx.posterEl('Dune: Part One', null, 'movie', null);
  const words = (n) => (typeof n === 'string' ? n : (n.children ?? []).map(words).join(''));
  assert.equal(words(poster), '', 'no text on the tile: the card prints the title once, under it');
  assert.ok(made.some((n) => n.props?.class === 'poster-fallback'), 'the tile itself is still there');
});

test('the fallback tile has no title rule left in the styles', () => {
  const css = fs.readFileSync('app/static/styles.css', 'utf8') + fs.readFileSync('app/static/settings.js', 'utf8');
  assert.doesNotMatch(css, /\.poster-fallback\s+span/);
});
