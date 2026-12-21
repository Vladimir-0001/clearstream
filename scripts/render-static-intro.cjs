'use strict';
// Render the same frames as the app, with a short dark tail for standalone previews.
const {createCanvas, Path2D} = require('@napi-rs/canvas');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {pipeline} = require('node:stream/promises');

const [mode, output] = process.argv.slice(2);
if (!['phone', 'widescreen'].includes(mode) || !output?.endsWith('.mp4')) {
  throw new Error('Usage: node scripts/render-static-intro.cjs phone|widescreen FILE.mp4');
}
const [w, h] = mode === 'phone' ? [900, 1950] : [1920, 1080];
const source = readFileSync(join(__dirname, '../app/static/intro.js'), 'utf8');
const split = source.indexOf('// Mount');
if (split < 0) throw new Error('Missing boundary between renderer and browser');
const env = {Path2D, document: {createElement: () => createCanvas(1, 1)}};
runInNewContext(source.slice(0, split) + 'globalThis.paint = frames();})();', env);

async function* frames() {
  const canvas = createCanvas(w, h);
  const c = canvas.getContext('2d');
  for (let i = 0; i <= 72; i++) {
    c.fillStyle = '#0a0a0c';
    c.fillRect(0, 0, w, h);
    if (i < 60) env.paint(c, w, h, i / 30);
    yield Buffer.from(canvas.data());
  }
}
async function encode() {
  const ff = spawn('ffmpeg', ['-nostdin', '-v', 'error', '-n', '-f', 'rawvideo', '-pix_fmt', 'rgba',
    '-s', w + 'x' + h, '-r', '30', '-i', 'pipe:0', '-an', '-vcodec', 'libx264', '-crf', '15',
    '-threads', '2', '-preset', 'fast', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', output],
  {stdio: ['pipe', 'inherit', 'inherit']});
  const [[status]] = await Promise.all([once(ff, 'close'), pipeline(frames(), ff.stdin)]);
  if (status !== 0) throw new Error('ffmpeg exited with ' + status);
}
encode().catch(err => { console.error(err.message); process.exitCode = 1; });
