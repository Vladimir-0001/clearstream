// Day 20 owner P0: no poster card over a title's display image, for films and series alike.
// Run: node --test tests/d20_title_hero.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');

const hero = () => {
  const start = source.indexOf('{ class: "title-hero" }');
  assert.ok(start > 0, 'the title page still has its hero');
  return source.slice(start, source.indexOf('{ class: "title-headline" }', start));
};

test('the title hero draws no poster card over the display image', () => {
  assert.doesNotMatch(hero(), /posterEl\(/);
  assert.doesNotMatch(css, /\.title-hero-content\s*>\s*\.poster/);
});

test('a title without a backdrop shows its poster as the display image, so the header is never blank', () => {
  const start = source.indexOf('const heroArt = title.backdrop || title.poster;');
  assert.ok(start > 0);
  const art = source.slice(start, source.indexOf('content.replaceChildren(', start));
  assert.match(art, /title\.backdrop \? "title-art" : "title-art is-poster"/);
  assert.match(art, /\{ src: artSrc\(title\.poster\) \}/); // day 38: through the NAS's art route
  assert.match(art, /"data-src": heroArt/, 'the same image is reused when the sheet re-renders');
  assert.match(css, /\.title-art\.is-poster \{/);
});
