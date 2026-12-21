'use strict';
// Check shipped assets without requiring a renderer on CI.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const read = name => readFileSync(path.resolve(__dirname, '..', name));
const text = name => read(name).toString('utf8');

test('the embedded and packaged wordmarks use the same Static outlines', () => {
  const word = text('app/static/brand/wordmark.svg');
  const sprite = text('app/static/index.html').split('<symbol id="i-wordmark"')[1].split('</symbol>')[0];
  assert.ok(word.includes('<title>Static</title>'));
  assert.deepEqual(sprite.match(/<path [^>]+>/g), word.match(/<path [^>]+>/g));
  for (const dir of ['apps/desktop/src/shell', 'apps/tv-web/www/img', 'apps/tv-web/launcher'])
    assert.equal(text(dir + '/wordmark.svg'), word);
});

test('web and TV tabs share the four-bar icon used for the small Windows sizes', () => {
  const small = text('app/static/favicon.svg');
  assert.equal(text('apps/tv-web/www/img/mark.svg'), small);
  assert.ok(text('apps/tv-web/www/index.html').includes('href="img/mark.svg"'));
  assert.ok(text('app/static/index.html').includes('href="/static/favicon.svg"'));
  assert.doesNotMatch(small, /<filter|<pattern/);
  // Small ICO entries are bottom-up, uncompressed BGRA. Check the actual pixels
  // across the middle of the screen, including where a bar meets its neighbour.
  const ico = read('apps/desktop/build/icon.ico');
  const ink = 0xff141315;
  const colours = [ink, 0xffe7c788, 0xffa6d6b1, 0xffa6c9db, 0xffff9b91, ink];
  for (const [i, size] of [16, 20, 24, 32].entries()) {
    const offset = ico.readUInt32LE(6 + i * 16 + 12);
    const pixels = offset + ico.readUInt32LE(offset);
    const at = (x, y) => ico.readUInt32LE(pixels + 4 * ((size - y - 1) * size + x));
    const row = Array.from({ length: size }, (_, x) => at(x, size / 2));
    assert.deepEqual(row.filter((color, x) => color !== row[x - 1]), colours, size + 'px');
    assert.equal(at(Math.floor(size * 6 / 16), Math.floor(size * 12 / 16)), 0xfffffaf1);
  }
});

function png(name, w, h, alpha = false) {
  const data = read(name);
  assert.equal(data.subarray(0, 8).toString('hex'), '89504e470d0a1a0a', name);
  assert.deepEqual([data.readUInt32BE(16), data.readUInt32BE(20), data[25]], [w, h, alpha ? 6 : 2], name);
}

test('packaged icons keep their sizes and the right layers transparent', () => {
  png('app/static/apple-touch-icon.png', 180, 180);
  for (const dest of ['mobile/assets/icon.png', 'apps/desktop/build/icon.png']) png(dest, 1024, 1024);
  png('mobile/assets/wordmark.png', 501, 66, true);
  const res = 'apps/android/app/src/main/res/';
  png(res + 'drawable-nodpi/wordmark.png', 608, 80, true);
  png(res + 'drawable-xhdpi/banner.png', 320, 180);
  png(res + 'mipmap-xxxhdpi/ic_launcher.png', 192, 192, true);
  png(res + 'mipmap-xxxhdpi/ic_launcher_foreground.png', 432, 432, true);
  for (const [name, n] of [['icon', 80], ['largeIcon', 130], ['icon-tizen', 512]])
    png('apps/tv-web/launcher/' + name + '.png', n, n);
  png('apps/tv-web/launcher/splash.png', 1920, 1080);
  const roku = 'apps/roku/images/';
  png(roku + 'wordmark.png', 456, 60, true);
  png(roku + 'icon_focus_fhd.png', 540, 405);
  png(roku + 'icon_focus_hd.png', 336, 210);
  png(roku + 'icon_side_hd.png', 108, 69);
  png(roku + 'splash_fhd.png', 1920, 1080);
  png(roku + 'splash_hd.png', 1280, 720);
});

test('Windows icon directory points at all ten complete images', () => {
  const data = read('apps/desktop/build/icon.ico');
  const sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256];
  assert.equal(data.readUInt16LE(4), sizes.length);
  let pos = 6 + 16 * sizes.length;
  sizes.forEach((size, i) => {
    const at = 6 + 16 * i;
    assert.equal(data[at] || 256, size);
    assert.equal(data[at + 1] || 256, size);
    assert.equal(data.readUInt32LE(at + 12), pos);
    assert.equal(size <= 64 ? data.readUInt32LE(pos + 4) : data.readUInt32BE(pos + 16), size);
    pos += data.readUInt32LE(at + 8);
  });
  assert.equal(pos, data.length);
});

function luminance(hex) {
  const channels = hex.match(/[\da-f]{2}/gi).map(x => parseInt(x, 16) / 255)
    .map(x => x <= .04045 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4);
  return .2126 * channels[0] + .7152 * channels[1] + .0722 * channels[2];
}

test('the proposal documents the contrast of every text level on each surface', () => {
  const rows = text('docs/redesign/static-identity.md').split('\n').filter(l => l.startsWith('| '))
    .map(l => l.slice(2, -2).replaceAll('`', '').split(' | '));
  const tokens = new Map(rows.filter(r => r.length === 3).map(([name, ...hex]) => [name, hex]));
  const colours = rows.filter(r => r.length === 6 && /^--[a-z]/.test(r[0]));
  assert.equal(colours.length, 9);
  for (const [fg, ...pairs] of colours) {
    ['--bg', '--bg-elevated', '--surface', '--surface-2', '--surface-3'].forEach((bg, j) => {
      const values = [0, 1].map(i => (luminance(tokens.get(fg)[i]) + .05) / (luminance(tokens.get(bg)[i]) + .05));
      assert.ok(values[1] >= 4.5, fg + ' against ' + bg);
      assert.equal(pairs[j], values.map(v => v.toFixed(2)).join(' / '));
    });
  }
});
