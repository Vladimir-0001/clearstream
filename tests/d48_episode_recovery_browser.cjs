'use strict';
// No listener or external media. sheet_browser intercepts even the player's actual byte requests.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const { launch, chrome, text, reply, DEFAULTS } = require('./sheet_browser.js');

const show = { id: 'tt0000001', kind: 'series', title: 'Sandbox Show' };
const target = { season: 5, episode: 10 };
const episodes = [1, 10].map(episode => ({ season: 5, episode, title: 'Part ' + episode, released: '2024-01-01' }));
const name = 'Sandbox Show · S5 E10';
const old = { hash: 'b'.repeat(40), name, added_by: 'you', season: 5, seasons: [5], episodes: [10],
  phase: 'error', label: 'Nobody is sharing this copy right now', progress: 0, dlspeed: 0, stream: null,
  wait: { stage: 'metadata', age: 37 * 3600, connected: false, stuck: true } };
const alternate = 'c'.repeat(40);
const release = { title: 'Sandbox.Show.S05E10.1080p-Alternate', provider: 'catalog_index', provider_name: 'Test indexer',
  torrent_url: 'tok-alt', key: alternate, tier_label: '1080p', size_bytes: 1e9, quality: { resolution: 1080 },
  availability: { level: 'good', label: '14 sharing' }, compat: { level: 'browser' }, confidence: {} };
const lookup = '/api/entertainment/releases/series/' + show.id;
const add = '/api/torrents/from-result';
const stream = '/api/media/510/stream';

function fixture() {
  const clip = execFileSync('ffmpeg', ['-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'testsrc2=s=160x90:r=12',
    '-t', '8', '-an', '-c:v', 'libvpx', '-threads', '1', '-deadline', 'realtime', '-f', 'webm', 'pipe:1']);
  const media = { id: 510, title: name, rel_path: name, kind: 'video', mime: 'video/webm', size: clip.length };
  const replacement = { hash: alternate, name, added_by: 'you', season: 5, seasons: [5], episodes: [10],
    tracked: true, phase: 'downloading', label: 'Downloading', progress: 0.5, dlspeed: 1e6,
    stream: { ready: true, fraction: 0.5, smooth: true, media } };
  const other = { ...replacement, hash: 'd'.repeat(40), name: 'Sandbox Show · S5 E1', episodes: [1],
    tracked: false, stream: { ready: true, media: { ...media, id: 501, title: 'Part 1', rel_path: 'Part 1' } } };
  let submitted = false;
  return {
    '/api/torrents': { transfer: { dl_info_speed: 0, up_info_speed: 0 }, torrents: [
      { hash: old.hash, name, title: name, stuck: true, state: 'metaDL', label: 'Not available',
        added_by: 'you', can_manage: true, size: 0, progress: 0, retry: { ...show, ...target } },
    ] },
    ['/api/entertainment/title/series/' + show.id]: { ...show, episodes },
    [lookup]: req => {
      const q = new URLSearchParams(req.query);
      const exact = q.get('season') === '5' && q.get('episode') === '10';
      return { title: show, target, complete: true, settled: true, sources: 1, errors: [], packs: [], excluded: {},
        queries: [], choices: exact ? [{ recommended: true, label: '1080p', alternates: [], release }] : [] };
    },
    [add]: req => {
      if (req.method !== 'POST' || req.body?.torrent_url !== release.torrent_url) return reply(422);
      submitted = true;
      return reply(201, { ok: true, info_hash: alternate, joined: false, name });
    },
    ['/api/entertainment/availability/series/' + show.id]: req => {
      const q = new URLSearchParams(req.query);
      if (q.has('library')) return { local: [], downloads: [], partial: true };
      const tracked = submitted && q.get('hashes') === alternate;
      return { local: [], downloads: tracked ? [old, other, replacement] : [old, other], indexing: false,
        version: tracked ? 'bb' : 'aa', episodes: episodes.map(e => ({ ...e, status: 'downloading', media_ids: [] })),
        summary: { ready: 0, missing: 0, downloading: 2, upcoming: 0, unknown: 0, total: 2, complete: false } };
    },
    '/api/media/510': media,
    '/api/media/510/display': { ...target, kind: 'series', title_id: show.id, title: show.title, subtitle: 'S5 · E10 · Part 10' },
    '/api/media/510/playback-info': { mode: 'direct', duration: 8, video: { codec: 'vp8' }, audio: [], convertible: false },
    '/api/media/510/subtitles': [],
    '/api/playback/510': () => ({ position: 0, duration: 8, server_time: Date.now() / 1000 }),
    [stream]: () => submitted ? text(clip, media.mime) : reply(404),
  };
}

const skip = (!chrome() && 'no Chrome or Chromium') ||
  (spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status !== 0 && 'no ffmpeg');
test('a member confirms one alternate and plays S5 E10 while the original still waits', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: fixture() });
  const writes = () => b.requests.filter(r => r.method !== 'GET' && r.path.startsWith('/api/torrents'));
  const streams = () => b.requests.filter(r => r.path.endsWith('/stream')).map(r => r.path);
  const submit = '#release-form button[type=submit]';
  const play = '.chooser-status button[aria-label="Play"]';
  try {
    await b.open('#/downloads');
    await b.click('.torrent-stuck:not([hidden]) [data-act=another]');
    await b.click('.choice-row button:not(:disabled)');
    await b.waitFor(() => document.querySelector('#release-dialog[open]'));
    assert.match(await b.evaluate(() => document.querySelector('#release-heading').textContent), /Sandbox Show.*S5 E10.*Part 10/);
    assert.doesNotMatch(await b.evaluate(() => document.querySelector('#release-dialog').innerText),
      /Test indexer|catalog_index|tok-alt|1080p-Alternate/);
    await b.click(submit);
    await b.waitFor(() => document.querySelector('#release-error').textContent.includes('right to download'));
    assert.deepEqual(writes(), [], 'no consent yet');
    await b.click('#release-attest');
    await b.click(submit);
    await b.waitFor(sel => !!document.querySelector(sel), { what: 'Play beside the confirmed episode' }, play);
    assert.deepEqual(writes().map(r => [r.method, r.path, r.body]), [['POST', add, {
      provider: release.provider, title: release.title, torrent_url: release.torrent_url, magnet_url: null, attest_rights: true,
    }]]);
    const csrf = Object.entries(writes()[0].headers).find(([key]) => key.toLowerCase() === 'x-csrf-token');
    assert.equal(csrf?.[1], DEFAULTS['/api/auth/session'].csrf_token);
    assert.deepEqual(streams(), [], 'Download must wait for a Play press');
    await b.click(play);
    const frames = await b.waitFor(() => {
      const video = document.querySelector('#player-dialog[open] video');
      if (!video || video.paused) return false;
      return new Promise(resolve => {
        let first;
        const sample = (_, frame) => {
          first ??= frame;
          if (frame.mediaTime - first.mediaTime < 1) video.requestVideoFrameCallback(sample);
          else resolve({ first, last: frame, src: new URL(video.currentSrc).pathname });
        };
        video.requestVideoFrameCallback(sample);
      });
    }, { what: 'one second of advancing video frames' });
    assert.ok(frames.last.presentedFrames > frames.first.presentedFrames);
    assert.equal(frames.src, stream);
    assert.deepEqual([...new Set(streams())], [stream]);
    assert.match(await b.evaluate(() => document.querySelector('#player-sub').textContent), /S5 E10.*Part 10/);
    assert.equal(writes().length, 1, 'no second add, cancellation or removal');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
