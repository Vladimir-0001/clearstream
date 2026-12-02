// P0 2026-11-21 (docs/IOS-PLAYBACK.md, "Resume that never started"): fragments a phone stored before the server fix
// carry an hvc1 init whose parameter sets are marked incomplete (copied from a hev1 MP4), which Apple never played.
// The greedy loader puts those inits right as it hands them to hls.js. Run: node --test tests/p0_hvcc.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const ctx = vm.createContext({ performance: { now: () => 0 } });
vm.runInContext(source.slice(source.indexOf('function completeHvcc('), source.indexOf('function parseVodPlaylist(')), ctx);
vm.runInContext(source.slice(source.indexOf('function greedyLoader('), source.indexOf('// ---------- scrub thumbnails')), ctx);

const box = (kind, payload) => Buffer.concat([Buffer.from([0, 0, (8 + payload.length) >> 8, (8 + payload.length) & 255]), Buffer.from(kind), payload]);
const hvcc = (arrays) => Buffer.concat([Buffer.from('01022000000090000000000078f000fcfdfafa00000f', 'hex'), Buffer.from([arrays.length]),
  ...arrays.map(([header, units]) => Buffer.concat([Buffer.from([header, 0, units.length]),
    ...units.map((u) => Buffer.concat([Buffer.from([0, u.length]), Buffer.from(u)]))]))]);
const init = (entry, record) => {
  const sampleEntry = box(entry, Buffer.concat([Buffer.alloc(78), box('hvcC', record), box('pasp', Buffer.alloc(8))]));
  const stsd = box('stsd', Buffer.concat([Buffer.alloc(4), Buffer.from([0, 0, 0, 1]), sampleEntry]));
  return Buffer.concat([box('ftyp', Buffer.from('iso5\0\0\2\0', 'binary')),
    box('moov', Buffer.concat([box('mvhd', Buffer.alloc(100)), box('trak', box('mdia', box('minf', box('stbl', stsd))))]))]);
};
const flags = (bytes) => {
  const d = Buffer.from(bytes), at = d.indexOf('hvcC') + 4, out = [];
  let p = at + 23;
  for (let n = d[at + 22]; n > 0; n--) {
    out.push(d[p]);
    const count = d.readUInt16BE(p + 1);
    p += 3;
    for (let i = 0; i < count; i++) p += 2 + d.readUInt16BE(p);
  }
  return out;
};
const arrayBuffer = (buf) => buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.length);
// The owner's film: VPS/SPS/PPS with array_completeness 0, plus an SEI array that is not a parameter set.
const FILM = hvcc([[0x20, [[0x40, 1, 12]]], [0x21, [[0x42, 1, 1, 2]]], [0x22, [[0x44, 1, 0xc1]]], [0x27, [[0x4e, 1]]]]);

test('a stored hvc1 init gets its parameter sets marked complete, and nothing else changes', () => {
  const before = init('hvc1', FILM), after = Buffer.from(ctx.completeHvcc(arrayBuffer(before)));
  assert.deepEqual(flags(before), [0x20, 0x21, 0x22, 0x27]);
  assert.deepEqual(flags(after), [0xa0, 0xa1, 0xa2, 0x27]);
  assert.equal(after.length, before.length);
  assert.equal([...after].filter((b, i) => b !== before[i]).length, 3);
  assert.deepEqual(Buffer.from(ctx.completeHvcc(arrayBuffer(after))), after, 'a fixed init stays as it is');
});

test('hev1, truncated and foreign data pass through unchanged', () => {
  for (const data of [init('hev1', FILM), init('hvc1', FILM).subarray(0, 120), init('hvc1', FILM.subarray(0, 30)), Buffer.alloc(0), Buffer.from('not an mp4')]) {
    assert.deepEqual(Buffer.from(ctx.completeHvcc(arrayBuffer(data))), data);
  }
});

test('the greedy loader hands hls.js the fixed init and the media untouched', async () => {
  const stored = { init: arrayBuffer(init('hvc1', FILM)), media: arrayBuffer(Buffer.from('media bytes')) };
  const feed = { get: async (_i, kind) => stored[kind].slice(0), release() {} };
  const Loader = ctx.greedyLoader(feed, class { constructor() { this.stats = { loading: {} }; } });
  const load = (url) => new Promise((resolve) => new Loader({}).load({ url }, {}, { onSuccess: ({ data }) => resolve(Buffer.from(data)), onError: resolve }));
  assert.deepEqual(flags(await load('/api/media/hls/s/init00035.mp4?playback_token=x')), [0xa0, 0xa1, 0xa2, 0x27]);
  assert.equal((await load('/api/media/hls/s/seg00035.m4s?playback_token=x')).toString(), 'media bytes');
});
