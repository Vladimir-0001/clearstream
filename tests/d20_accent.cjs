// Day 20 owner pick: one accent everywhere, the wordmark's aqua-to-sky (docs/BRAND.md "Accent: one everywhere").
// The web app's periwinkle #8b9bff (and the indigo glows and tints derived from it) must not come back.
// Run: node --test tests/d20_accent.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const SHEETS = ['app/static/base.css', 'app/static/styles.css', 'apps/tv-web/www/css/tv.css'];
const read = (path) => fs.readFileSync(path, 'utf8');
const base = read('app/static/base.css');
const css = read('app/static/styles.css');
const brand = read('docs/BRAND.md');

// The :root token NAME of base.css, as written.
const token = (name) => {
  const m = base.match(new RegExp(`^\\s*--${name}:\\s*([^;]+);`, 'm'));
  assert.ok(m, `base.css defines --${name}`);
  return m[1].trim();
};
const rgbOf = (hex) => {
  const h = hex.replace('#', '');
  const full = h.length === 3 ? [...h].map((c) => c + c).join('') : h;
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16));
};
const luminance = ([r, g, b]) => {
  const lin = (c) => ((c /= 255) <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
};
const contrast = (a, b) => {
  const [x, y] = [luminance(rgbOf(a)), luminance(rgbOf(b))].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
};
// Every colour a sheet writes as #hex or rgb()/rgba(), as [r, g, b] with where it was found.
const colours = (text) => {
  const found = [];
  for (const m of text.matchAll(/#([0-9a-f]{6}|[0-9a-f]{3})\b/gi)) found.push([rgbOf(m[0]), m[0]]);
  for (const m of text.matchAll(/rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/gi)) found.push([[+m[1], +m[2], +m[3]], m[0]]);
  return found;
};
const hsl = ([r, g, b]) => {
  [r, g, b] = [r / 255, g / 255, b / 255];
  const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
  if (!d) return [0, 0, l];
  const s = d / (1 - Math.abs(2 * l - 1));
  const h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [(h * 60 + 360) % 360, s, l];
};

test('periwinkle #8b9bff is gone from every stylesheet, in hex and rgb() forms', () => {
  for (const path of SHEETS) {
    const text = read(path);
    assert.doesNotMatch(text, /#8b9bff\b/i, path);
    assert.doesNotMatch(text, /rgba?\(\s*139[\s,]+155[\s,]+255\b/, path);
    assert.doesNotMatch(text, /#6d7ef7\b/i, `${path}: the old --accent-strong`);
    assert.doesNotMatch(text, /rgba?\(\s*99[\s,]+102[\s,]+241\b/, `${path}: the indigo glow`);
  }
});

test('no stylesheet brings back a periwinkle or indigo colour by another value', () => {
  // Hues 225-260 (indigo, periwinkle, violet-blue) that are saturated enough to read as a colour, not a grey.
  for (const path of SHEETS) {
    for (const [rgb, written] of colours(read(path))) {
      const [h, s, l] = hsl(rgb);
      const tinted = h >= 225 && h <= 260 && s >= 0.25 && l >= 0.08;
      assert.ok(!tinted, `${path}: ${written} is periwinkle/indigo (hue ${Math.round(h)})`);
    }
  }
});

test('the accent token is the brand colour, and the brand tokens are the wordmark gradient', () => {
  const [aqua, sky] = (brand.match(/gradient `(#[0-9a-f]{6})` → `(#[0-9a-f]{6})`/i) || []).slice(1);
  assert.equal(aqua, '#5eead4', 'BRAND.md Identity still names the aqua stop');
  assert.equal(sky, '#38bdf8', 'BRAND.md Identity still names the sky stop');
  assert.equal(token('brand-aqua').toLowerCase(), aqua);
  assert.equal(token('brand-sky').toLowerCase(), sky);
  assert.equal(token('accent').toLowerCase(), sky, 'the solid accent is the sky stop');
  assert.equal(token('brand-gradient').toLowerCase(), `linear-gradient(90deg, ${aqua}, ${sky})`);
  assert.match(token('accent-soft'), /^rgb\(56 189 248 \/ 0\.\d+\)$/, '--accent-soft is the sky stop, faded');
  // The TV app already speaks the same two colours.
  const tv = read('apps/tv-web/www/css/tv.css');
  assert.match(tv, new RegExp(`--aqua:\\s*${aqua}`, 'i'));
  assert.match(tv, new RegExp(`--sky:\\s*${sky}`, 'i'));
});

test('the accent is readable on every surface: AA for text, 3:1 for focus rings, and dark text on it', () => {
  const accent = token('accent');
  for (const surface of ['bg', 'bg-elevated', 'surface', 'surface-2', 'surface-3']) {
    const ratio = contrast(accent, token(surface));
    assert.ok(ratio >= 4.5, `--accent on --${surface}: ${ratio.toFixed(2)}:1`);
  }
  // .badge writes #0a0a0c on the accent.
  assert.ok(contrast(accent, '#0a0a0c') >= 4.5);
  assert.match(base, /:focus-visible \{\s*outline: 2px solid var\(--accent\);/, 'focus rings use the accent');
});

test('fills big enough to carry it use the brand gradient; the gradient stays off small things', () => {
  const rule = (selector) => {
    const at = css.indexOf(`${selector} {`);
    assert.ok(at >= 0, `styles.css has ${selector}`);
    return css.slice(at, css.indexOf('}', at));
  };
  for (const selector of ['.primary-nav a[aria-current="page"]::after', '.resume-bar span', '.progress-fill',
    '.prep-meter::-webkit-progress-value', '.prep-meter::-moz-progress-bar', '.boot-bar::after']) {
    assert.match(rule(selector), /background:\s*var\(--brand-gradient\);/, selector);
  }
  assert.doesNotMatch(base, /outline:[^;]*gradient/, 'an outline cannot draw a gradient');
  assert.match(rule('.tag.is-accent'), /color:\s*var\(--accent\);/, 'chips keep the solid accent');
});
