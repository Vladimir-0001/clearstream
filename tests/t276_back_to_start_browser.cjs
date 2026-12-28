'use strict';
// Bugfinder #276 (docs/STREAMING.md "December 27: the stall after a tap back to the start"), in real Chrome
// (tests/sheet_browser.js) with the real hls.js. A resume opens a session whose encoder starts its first piece a little
// past its place in the listing (27-57 ms on a real iPhone). hls.js takes its timing anchor from that piece and keeps
// it for every piece within 1 s of it, so a tap back to 0:00 put the first piece's key frame 57 ms before 0: the browser
// threw it away with the rest of its run of frames, and no picture came until the player's 10 s look started again.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/t276_back_to_start_browser.cjs. Skipped without Chrome or ffmpeg.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome, reply } = require('./sheet_browser.js');

const haveFfmpeg = spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status === 0;
const skip = (!chrome() && 'no Chrome or Chromium') || (!haveFfmpeg && 'no ffmpeg');
const DURATION = 40;
const SAVED = 12; // the resume point: piece 6 of 2 s pieces
const RESUME_PIECE = 6;
const LATE = 0.057; // how far past its place the resume's encoder starts its pieces (the phone's trace, run 1)
const VIDEO = '#player-dialog video';
const MEDIA = { id: 1, title: 'Fixture.Film.mkv', rel_path: 'Films/Fixture.Film.mkv', kind: 'video', size: 2e6, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true, downloading: null,
  audio: [{ codec: 'aac', channels: 1 }] };

// The boxes of an MP4 between two offsets: [type, start, size].
function* boxes(buf, from, to) {
  for (let at = from; at + 8 <= to;) {
    const size = buf.readUInt32BE(at);
    yield [buf.toString('latin1', at + 4, at + 8), at, size];
    at += size;
  }
}

// Each track's timescale, from the init segment's mdhd boxes (track 1 the picture, track 2 the sound, as ffmpeg writes them).
function timescales(init) {
  const out = [];
  for (let at = init.indexOf('mdhd'); at >= 0; at = init.indexOf('mdhd', at + 4)) out.push(init.readUInt32BE(at + (init[at + 4] ? 24 : 16)));
  return out;
}

// A piece whose every fragment decode time is `late` seconds later, as the resume session's encoder writes them.
function stampedLate(piece, scales, late) {
  const buf = Buffer.from(piece);
  for (const [type, at, size] of boxes(buf, 0, buf.length)) {
    if (type !== 'moof') continue;
    for (const [t2, at2, size2] of boxes(buf, at + 8, at + size)) {
      if (t2 !== 'traf') continue;
      let track = 0;
      for (const [t3, at3] of boxes(buf, at2 + 8, at2 + size2)) {
        if (t3 === 'tfhd') track = buf.readUInt32BE(at3 + 12);
        if (t3 !== 'tfdt') continue;
        const add = BigInt(Math.round(late * scales[track - 1]));
        if (buf[at3 + 8]) buf.writeBigUInt64BE(buf.readBigUInt64BE(at3 + 12) + add, at3 + 12);
        else buf.writeUInt32BE(buf.readUInt32BE(at3 + 12) + Number(add), at3 + 12);
      }
    }
  }
  return buf;
}

// The film (a test pattern, a key frame every 2 s, a tone) as the NAS's VOD listing: 2 s pieces from 0, the pieces from
// the resume point on stamped `late` seconds late (the resume's encoder), the ones before it on time (stored from an
// earlier session). `shift` moves every piece: a film whose own times don't start at 0.
function fixture({ late = LATE, shift = 0 } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-t276-'));
  const film = path.join(dir, 'film.mp4');
  const ff = (args) => execFileSync('ffmpeg', ['-v', 'error', '-y', ...args], { stdio: 'pipe' });
  ff(['-f', 'lavfi', '-i', `testsrc=size=160x90:rate=15:duration=${DURATION}`, '-f', 'lavfi', '-i', `sine=frequency=440:duration=${DURATION}`,
    '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-g', '30', '-keyint_min', '30', '-sc_threshold', '0', '-b:v', '60k',
    '-c:a', 'aac', '-b:a', '24k', '-shortest', film]);
  const out = path.join(dir, 'hls');
  fs.mkdirSync(out);
  ff(['-i', film, '-c', 'copy', '-f', 'hls', '-hls_time', '2', '-hls_playlist_type', 'vod', '-hls_segment_type', 'fmp4',
    '-hls_fmp4_init_filename', 'init.mp4', '-hls_segment_filename', path.join(out, 'seg%d.m4s'), path.join(out, 'index.m3u8')]);
  const scales = timescales(fs.readFileSync(path.join(out, 'init.mp4')));
  assert.equal(scales.length, 2, 'the init segment has a picture and a sound track');
  const read = (name) => {
    const file = path.join(out, name);
    if (!fs.existsSync(file)) return null;
    const raw = fs.readFileSync(file), piece = /^seg(\d+)\.m4s$/.exec(name);
    if (!piece) return raw;
    const by = shift + (Number(piece[1]) >= RESUME_PIECE ? late : 0);
    return by ? stampedLate(raw, scales, by) : raw;
  };
  return { read, scales, drop: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

function nas(files) {
  const asks = [];
  const bytes = (raw, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw, type });
  const answers = new Proxy({
    '/api/media/1': MEDIA, '/api/media/1/playback-info': INFO,
    '/api/playback/1': (req) => (req.method === 'PUT' ? reply(204) : { position: SAVED, duration: DURATION, updated_at: 1, server_time: Date.now() / 1000 }),
    '/api/media/1/hls': (req) => {
      asks.push(Number(new URLSearchParams(req.query).get('start')) || 0);
      return { session: 's0', playlist: '/api/media/hls/s0/index.m3u8', start: 0, timeline: 'vod' };
    },
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      const m = /^\/api\/media\/hls\/s0(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[1]) return reply(204); // the session's DELETE
      if (m[1] === 'stats') return {};
      const raw = files.read(m[1]);
      if (!raw) return reply(404, { detail: 'no' });
      return bytes(raw, m[1].endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : m[1].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, asks };
}

test('fixture: the resume pieces are stamped 57 ms late, the earlier ones on time', { skip: !haveFfmpeg && 'no ffmpeg' }, () => {
  const files = fixture();
  try {
    const first = (name) => {
      const buf = files.read(name);
      const at = buf.indexOf('tfdt');
      return (buf[at + 4] ? Number(buf.readBigUInt64BE(at + 8)) : buf.readUInt32BE(at + 8)) / files.scales[0];
    };
    assert.equal(first('seg0.m4s'), 0);
    assert.ok(Math.abs(first(`seg${RESUME_PIECE}.m4s`) - (SAVED + LATE)) < 0.001, `piece ${RESUME_PIECE} starts at ${first(`seg${RESUME_PIECE}.m4s`)}`);
  } finally {
    files.drop();
  }
});

// Each SourceBuffer hls.js adds, for reading the picture's and the sound's own placement (timestampOffset, buffered).
const HOOK = `(() => {
  const add = MediaSource.prototype.addSourceBuffer;
  window.__sbs = [];
  MediaSource.prototype.addSourceBuffer = function (type) { const sb = add.call(this, type); window.__sbs.push({ ms: this, type, sb }); return sb; };
})();`;
const tracks = () => window.__sbs.filter(({ ms }) => ms.readyState === 'open').map(({ type, sb }) =>
  ({ type, offset: sb.timestampOffset, start: sb.buffered.length ? sb.buffered.start(0) : null }));

// The NAS's pieces carry the picture and the sound together (one fMP4), so hls.js feeds them through ONE SourceBuffer:
// one timestampOffset places both, and the fix cannot move one without the other. Returns that buffer's placement.
async function muxed(b) {
  const all = await b.evaluate(tracks);
  assert.equal(all.length, 1, `one buffer for picture and sound: ${all.map((t) => t.type)}`);
  assert.match(all[0].type, /^video\/mp4;.*avc1.*mp4a|^video\/mp4;.*mp4a.*avc1/, all[0].type);
  return all[0];
}

// Open the film saved at 0:12, play it and wait for it to run on. Returns where the picture first moved.
async function resume(b, server, { from = SAVED } = {}) {
  await b.open('#/watch/1');
  await b.waitFor((sel) => document.querySelector(sel), { what: 'the player' }, VIDEO);
  await b.evaluate((sel) => { const v = document.querySelector(sel); v.addEventListener('playing', () => { window.__firstPlaying ??= v.currentTime; }); }, VIDEO);
  await b.send('Runtime.evaluate', { expression: `document.querySelector(${JSON.stringify(VIDEO)}).play()`, userGesture: true, awaitPromise: true });
  await b.waitFor((sel, at) => { const v = document.querySelector(sel); return v && !v.paused && v.currentTime > at + 1; },
    { what: 'the film playing on from the resume point', timeout: 30000 }, VIDEO, from);
  assert.ok(server.asks.length >= 1 && Math.abs(server.asks[0] - SAVED) < 1, `the session was asked from the resume point (${server.asks})`);
  return b.evaluate(() => window.__firstPlaying);
}

// The tap back to 0:00 that stalled (bugfinder #276): the picture must move again within 3 s, on the same session.
async function backToStart(b, server) {
  const asked = server.asks.length;
  await b.evaluate((sel) => { document.querySelector(sel).currentTime = 0; }, VIDEO);
  const t0 = Date.now();
  await b.waitFor((sel) => { const v = document.querySelector(sel); return !v.seeking && !v.paused && v.readyState >= 3 && v.currentTime > 0.5 && v.currentTime < 5; },
    { what: 'the picture moving again from 0:00 (bugfinder #276: it stalled ~10 s, then the player started over)', timeout: 3000 }, VIDEO);
  const ms = Date.now() - t0;
  assert.equal(server.asks.length, asked, `the same session plays it (no start-over): ${server.asks}`);
  assert.ok(ms < 3000, `${ms} ms`);
  return ms;
}

async function withFilm(options, body) {
  const files = fixture(options);
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: HOOK });
    await body(b, server);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
}

test('a resume, then a tap back to 0:00: the picture starts within 3 s (bugfinder #276: none until the 10 s look)', { skip, timeout: 120000 }, () =>
  withFilm({}, async (b, server) => {
    await resume(b, server);
    await backToStart(b, server);
    const start = await b.evaluate((sel) => { const r = document.querySelector(sel).buffered; return r.length ? r.start(0) : null; }, VIDEO);
    assert.ok(start !== null && start <= 0.1, `the first piece is in the buffer from 0:00 (it starts at ${start})`);
  }));

// The lead's checks on the fix: it moves where every resume's pieces land, not only the tap back.
test('a plain resume keeps its place, the picture and the sound are placed alike, on the film\'s own clock (subtitles follow it)', { skip, timeout: 120000 }, () =>
  withFilm({}, async (b, server) => {
    const first = await resume(b, server);
    assert.ok(first >= SAVED - 0.1 && first < SAVED + 0.5, `the picture first moved at ${first} (saved: ${SAVED})`);
    const one = await muxed(b);
    // The resume piece lands at its own time (12.057 s), so the video's clock is the film's, where the app's subtitles
    // (timed by currentTime + the session's offset) are cut; before, at 12.000, 57 ms ahead of the film's clock.
    assert.ok(Math.abs(one.start - (SAVED + LATE)) < 0.02, `the resume piece is placed at ${one.start}, its own time is ${SAVED + LATE}`);
  }));

test('an honestly late first piece (1.5 s, past the fix\'s 1 s) keeps hls.js\'s own anchor and plays from the resume point', { skip, timeout: 120000 }, () =>
  withFilm({ late: 1.5 }, async (b, server) => {
    const first = await resume(b, server);
    assert.ok(first >= SAVED - 0.1 && first < SAVED + 0.5, `the picture first moved at ${first}`);
    const one = await muxed(b);
    assert.ok(Math.abs(one.offset + 1.5) < 0.01, `untouched: timestampOffset ${one.offset}`);
  }));

for (const shift of [0.1, 0.5]) {
  test(`a film whose own times start at ${shift} s: the resume plays, and a tap back to 0:00 plays within 3 s`, { skip, timeout: 120000 }, () =>
    withFilm({ late: 0, shift }, async (b, server) => {
      const first = await resume(b, server);
      assert.ok(first >= SAVED - 0.1 && first < SAVED + shift + 0.5, `the picture first moved at ${first}`);
      await muxed(b);
      await backToStart(b, server);
    }));
}
