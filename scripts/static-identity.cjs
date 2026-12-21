'use strict';
// Build from the three outline files. Only FFmpeg with the librsvg decoder is needed.
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { execFileSync } = require('node:child_process');
const root = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const word = read('app/static/brand/wordmark.svg');
const mark = read('app/static/brand/mark.svg');
const small = read('app/static/favicon.svg');
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'static-art-'));
const source = path.join(temp, 'art.svg');
const check = process.argv.includes('--check');

function publish(name, data) {
  const dest = path.join(root, name);
  if (check) {
    if (!fs.readFileSync(dest).equals(Buffer.from(data))) throw new Error('Stale asset: ' + name);
  } else fs.writeFileSync(dest, data);
}

function render(svg, width, height, alpha = false, ico = false) {
  fs.writeFileSync(source, svg);
  const args = ['-nostdin', '-v', 'error', '-threads', '1', '-f', 'image2', '-pattern_type', 'none',
    '-c:v', 'librsvg', '-width', String(width), '-height', String(height), '-i', source,
    '-frames:v', '1', '-threads', '1'];
  if (ico) {
    const file = path.join(temp, 'small.ico');
    execFileSync('ffmpeg', [...args, '-pix_fmt', 'bgra', '-c:v', 'bmp', '-y', file]);
    return fs.readFileSync(file).subarray(22); // one ICO header (6) and one directory entry (16)
  }
  return execFileSync('ffmpeg', [...args, '-pix_fmt', alpha ? 'rgba' : 'rgb24', '-c:v', 'png',
    '-compression_level', '9', '-pred', 'mixed', '-f', 'image2pipe', 'pipe:1'], { maxBuffer: 8 << 20 });
}

// Windows needs a directory of sizes. Keep the small entries as DIBs and larger ones as PNG.
function windowsIcon() {
  const sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256];
  const header = Buffer.alloc(6 + 16 * sizes.length);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(sizes.length, 4);
  let offset = header.length;
  const icons = sizes.map((size, i) => {
    const data = render(size <= 32 ? small : mark, size, size, true, size <= 64);
    const at = 6 + i * 16;
    header[at] = header[at + 1] = size % 256;
    header.writeUInt16LE(1, at + 4);
    header.writeUInt16LE(32, at + 6);
    header.writeUInt32LE(data.length, at + 8);
    header.writeUInt32LE(offset, at + 12);
    offset += data.length;
    return data;
  });
  publish('apps/desktop/build/icon.ico', Buffer.concat([header, ...icons]));
}

function svg(w, h, body) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}">${body}</svg>`;
}
const inset = (art, x, y, w, h) => art.replace('<svg ', `<svg x="${x}" y="${y}" width="${w}" height="${h}" `);
const tile = '<rect width="100%" height="100%" fill="#0b0b0f"/>';
function splash(dest, w, h, width, ratio = 0) {
  const height = width / 7.6;
  // The web boot stack reserves 22px of space plus the 2px progress bar below its lettering.
  const wash = ratio ? `<defs><radialGradient id="sky" cx=".5" cy="0" r=".5" gradientTransform="translate(-.2 0) scale(1.4 1)">
    <stop stop-color="#0e1a21"/><stop offset="1" stop-color="#0a0a0c"/></radialGradient></defs>
    <rect width="100%" height="100%" fill="url(#sky)"/>` : tile;
  const logo = inset(word, (w - width) / 2, (h - height) / 2 - 12 * ratio, width, height);
  publish(dest, render(svg(w, h, wash + logo), w, h));
}

// The casing is supplied by the platform for adaptive icons and by the artwork for banners.
const screen = mark.replace(/<g id="housing">[^]*?<\/g>/, '');
function banner(dest, w, h) {
  const bars = ['#f7f4ed', '#e7c788', '#a6d6b1', '#a6c9db', '#ff9b91'];
  const wash = bars.map((color, i) =>
    `<rect x="${i * w / bars.length}" width="${w / bars.length}" height="${h}" fill="${color}" opacity=".18"/>`).join('');
  const fade = `<defs><linearGradient id="fade" x2="0" y2="1">
    <stop stop-color="#0b0b0f" stop-opacity="0"/><stop offset=".87" stop-color="#0b0b0f"/>
    </linearGradient></defs><rect width="100%" height="100%" fill="url(#fade)"/>`;
  const size = h * .6;
  const icon = inset(screen, (w - size) / 2, h / 12, size, size);
  const width = Math.min(w * .8, h * 152 / 180);
  const caption = inset(word, (w - width) / 2, h * .7, width, width / 7.6);
  publish(dest, render(svg(w, h, tile + wash + fade + icon + caption), w, h));
}

const bleed = mark.replace(' rx="38"', ''); // platform masks the opaque square

// Generate listing assets from the original outlines, independently of the installed client artwork.
function playStore() {
  const dir = 'apps/android/app/build/play-store/';
  if (!check) fs.mkdirSync(path.join(root, dir), { recursive: true });
  publish(dir + 'icon.png', render(bleed, 512, 512, true));
  banner(dir + 'tv-banner.png', 1280, 720);
  banner(dir + 'feature.png', 1024, 500);
}

function build() {
  for (const dir of ['apps/desktop/src/shell', 'apps/tv-web/www/img', 'apps/tv-web/launcher'])
    publish(dir + '/wordmark.svg', word);
  publish('apps/tv-web/www/img/mark.svg', small);
  const html = read('app/static/index.html');
  const symbol = word.trim().replace('<svg xmlns="http://www.w3.org/2000/svg"', '<symbol id="i-wordmark" stroke="none"')
    .replace(/\s*<title>.*?<\/title>/, '').replace('</svg>', '</symbol>').replaceAll('\n', '\n      ');
  if (!html.includes('<symbol id="i-wordmark"')) throw new Error('Missing wordmark in web sprite');
  publish('app/static/index.html', html.replace(/<symbol id="i-wordmark"[^]*?<\/symbol>/, symbol));

  const res = 'apps/android/app/src/main/res/';
  const roku = 'apps/roku/images/';
  const tv = 'apps/tv-web/launcher/';
  const large = render(bleed, 1024, 1024);
  publish('mobile/assets/icon.png', large);
  publish('apps/desktop/build/icon.png', large);
  publish('app/static/apple-touch-icon.png', render(bleed, 180, 180));
  publish('mobile/assets/wordmark.png', render(word, 501, 66, true));
  publish(res + 'drawable-nodpi/wordmark.png', render(word, 608, 80, true));
  publish(res + 'mipmap-xxxhdpi/ic_launcher.png', render(mark, 192, 192, true));
  // The CRT fits within the 66 dp safe circle on the 108 dp adaptive canvas.
  publish(res + 'mipmap-xxxhdpi/ic_launcher_foreground.png',
    render(svg(432, 432, inset(screen, 66, 66, 300, 300)), 432, 432, true));
  banner(res + 'drawable-xhdpi/banner.png', 320, 180);
  windowsIcon();
  for (const [name, n] of [['icon', 80], ['largeIcon', 130], ['icon-tizen', 512]])
    publish(tv + name + '.png', render(bleed, n, n));
  splash(tv + 'splash.png', 1920, 1080, 456);
  publish(roku + 'wordmark.png', render(word, 456, 60, true));
  for (const [name, w, h] of [['focus_fhd', 540, 405], ['focus_hd', 336, 210], ['side_hd', 108, 69]])
    banner(roku + 'icon_' + name + '.png', w, h);
  splash(roku + 'splash_fhd.png', 1920, 1080, 691);
  splash(roku + 'splash_hd.png', 1280, 720, 461);
  for (const [, dest, w, h, ratio] of html.matchAll(/href="\/(static\/launch\/launch-(\d+)x(\d+)\.png)".*?pixel-ratio: (\d)/g))
    splash('app/' + dest, +w, +h, 198 * ratio, +ratio);
}

try {
  if (process.argv.includes('--play-store')) playStore();
  else build();
} finally {
  for (const file of [source, path.join(temp, 'small.ico')]) if (fs.existsSync(file)) fs.unlinkSync(file);
  fs.rmdirSync(temp);
}
