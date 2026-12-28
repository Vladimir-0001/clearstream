'use strict';
// Day 39 P0 (on a projector): Next episode and the settings could not be reached with a remote. The TV app
// (apps/tv-web/www) runs whole in headless Chrome at 1920x1080 (the projector's page size) and the player's controls
// are walked with the arrow keys only. A fake DOM can't catch this: the bug was layout. #585 pushed Subtitles,
// Quality and Next episode to the right end of the row (.osd-gap), so the scrub bar above was nearer to Start over
// than Subtitles was, and Right went up to it; Down came back to Start over. Nothing past the gap could be reached.
// docs/TV-FINDING-AND-PLAYER.md "P0: the remote couldn't reach the right side". Run: LANG=en_US.UTF-8 TZ=UTC node
// --test tests/d39_tv_player_dpad_browser.cjs. Skipped without Chrome or Chromium. CS_TV_SHOTS=<dir> also saves a
// screenshot of the controls with each focus.
// D1  Right walks every control in order, Pause to Next episode, each one visibly focused, and stops at the end.
// D2  Left walks back the same way; Up from any control reaches the scrub bar, Down from it returns to that control.
// D3  Next episode opens the next episode; Subtitles opens its menu; Back closes the menu, then the player.
// D4  Skip Intro: Up, Up reaches the pill and the focused pill stays where it showed, on screen and ringed. The
//     shared focus rule (.f.is-focus, position: relative) once beat the pill's own position: absolute and threw the
//     focused pill off screen, top left (docs/SKIP-INTRO.md).
// D5  Skip Intro, one OK: controls hidden (Info), the pill is drawn selected on screen once its first second is over,
//     and one Enter skips to the opening's end; the D-pad focus never moved (docs/SKIP-INTRO.md "Remote").
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, text, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const WWW = path.join(__dirname, '..', 'apps', 'tv-web', 'www');
const SHOTS = process.env.CS_TV_SHOTS || '';
// The page reaches the app's own parts the way apps/tv-web/tests/tv_harness.js does (a hook added before boot).
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { player: player, nav: nav, lib: lib, account: account };\n';
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2' };

function files() {
  const out = {};
  const walk = (dir) => {
    for (const name of fs.readdirSync(dir)) {
      const full = path.join(dir, name);
      if (fs.statSync(full).isDirectory()) { walk(full); continue; }
      const route = '/' + path.relative(WWW, full).split(path.sep).join('/');
      if (route === '/index.html') continue;
      let body = fs.readFileSync(full);
      if (route === '/js/app.js') {
        const app = body.toString('utf8');
        assert.equal(app.split(BOOT_MARKER).length, 2, 'app.js has the boot marker once');
        body = Buffer.from(app.replace(BOOT_MARKER, HOOK + BOOT_MARKER));
      }
      out[route] = text(body, TYPES[path.extname(full)] || 'application/octet-stream');
    }
  };
  walk(WWW);
  return out;
}

const EP = (i) => ({ season: 1, episodes: [i], media: { id: 10 + i, title: `Sandbox Show S01E0${i}`, kind: 'video',
  rel_path: `Sandbox Show/Season 01/Sandbox Show S01E0${i}.mkv`, size: 1 } });
const SHOW = { kind: 'series', name: 'Sandbox Show', title: { id: 'tt0000002', title: 'Sandbox Show' }, files: [EP(1), EP(2)] };
// Two audio tracks (Audio shows), a conversion the NAS can lower (Quality shows), text subtitles (Subtitles shows).
const INFO = { mode: 'transcode', duration: 1320, audio: [{ language: 'eng', default: true }, { language: 'spa' }], convertible: true, downloading: null };
const SUBS = [{ id: 's1', language: 'eng', title: 'English' }];
// The NAS starts a session whose one fragment never arrives, so the player is set up but the video never plays and
// the controls stay up.
const never = () => new Promise(() => {});
const PLAYLIST = '#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:4.0,\nseg0.ts\n';

async function tvPlayer(scenario) {
  let pending = scenario === 'pending playlist', exits = scenario === 'encoder exits' ? 3 : 0;
  const hls = [];
  const answers = {
    ...files(),
    '/static/episodes.js': text(fs.readFileSync(path.join(__dirname, "../app/static/episodes.js")), "text/javascript"),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: [SHOW], total: 1 },
    '/api/library/series/tt0000002/episodes': { title: SHOW.title, episodes: [
      { season: 1, episode: 1, title: 'Arrival', status: 'ready', media_ids: [11] },
      { season: 1, episode: 2, title: 'The crossing', status: 'ready', media_ids: [12] },
      { season: 1, episode: 3, title: 'Beyond the ridge', status: 'missing' },
      { season: 1, episode: 4, title: 'Home', status: 'upcoming' },
      { season: 2, episode: 1, title: 'The river', status: 'upcoming' },
    ] },
    '/api/playback': [], '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] },
  };
  if (scenario === 'intro') answers['/api/media/11/intro'] = { start: 0, end: 50 };
  // #109: the viewer's own point in each episode, as the server's inventory now carries it (docs/EPISODES.md).
  if (scenario === 'watch marks') {
    const eps = answers['/api/library/series/tt0000002/episodes'].episodes;
    Object.assign(eps[0], { position: 1300, duration: 1320, overview: 'Unspoken words' });
    Object.assign(eps[1], { position: 528, duration: 1320, overview: 'Unspoken words' });
  }
  for (const ep of SHOW.files) {
    const id = ep.media.id;
    answers[`/api/media/${id}/playback-info`] = exits ? { ...INFO, downloading: { playable_seconds: 30 } } : INFO;
    answers[`/api/media/${id}/subtitles`] = SUBS;
    answers[`/api/media/${id}/display`] = { kind: 'series', subtitle: `S1 E${id - 10}`, next: id === 11 ? { media_id: id + 1, season: 1, episode: id - 9 } : null };
    answers[`/api/media/${id}/hls`] = () => { hls.push(id); return { session: `s${id}`, playlist: `/api/media/hls/s${id}/index.m3u8`, start: 0, timeline: 'event' }; };
    answers[`/api/media/hls/s${id}/index.m3u8`] = () => {
      if (exits) {
        exits--;
        return reply(404, { detail: 'Playback session has ended' }, [{ name: 'X-Clearstream-Ended', value: 'encoder' }]);
      }
      if (!pending) return text(PLAYLIST, 'application/vnd.apple.mpegurl');
      pending = false;
      return reply(503, { reason: 'playlist_pending' });
    };
    answers[`/api/media/hls/s${id}/seg0.ts`] = never;
    const saved = scenario === 'resume episode' && id === 12;
    // 'fast clock': the place answers without the server's clock, so the TV's clock is unverified. (Not a 503: a failed
    // ask is an unknown place, apps/tv-web/README.md "Unknown place on the TV", and the player says so.)
    answers[`/api/playback/${id}`] = scenario === 'fast clock' ? { position: 0, duration: 0 } : () => ({
      position: saved ? 600 : 0, duration: saved ? INFO.duration : 0, server_time: Date.now() / 1000,
    });
  }
  const b = await launch({ answers, staticDir: WWW, viewport: { width: 1920, height: 1080 },
    storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }) } });
  b.hls = hls;
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => window.__tvHarness && window.__tvHarness.lib.byMedia && window.__tvHarness.lib.byMedia[11], { what: 'the TV app to load its library' });
    await b.evaluate(() => { const H = window.__tvHarness, g = H.lib.byMedia[11]; H.player.open({ media: g.files[0].media, group: g }); });
    if (answers['/api/media/11/playback-info'].downloading) return b;
    // Every control the episode has is shown before the walk: Audio, Subtitles, Quality, Next episode.
    await b.waitFor(() => {
      const row = document.querySelector('.player .osd-buttons');
      return row && ['Audio', 'Subtitles', 'Quality'].every((n) => !row.querySelector(`[aria-label="${n}"]`).classList.contains('hidden'))
        && !row.querySelector('.osd-btn.next').classList.contains('hidden');
    }, { what: 'Audio, Subtitles, Quality and Next episode to show' });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

// What has the D-pad focus (the app's own focus ring, .is-focus), with its box and whether it shows.
const focusNow = () => {
  const els = [...document.querySelectorAll('.is-focus')];
  const el = els[els.length - 1];
  if (!el) return null;
  const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
  const name = el.getAttribute('aria-label') || el.textContent.replace(/\s+/g, ' ').trim();
  const ring = cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0 || cs.boxShadow !== 'none' || cs.backgroundColor !== 'rgba(0, 0, 0, 0)';
  return { name, count: els.length, left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height,
    inView: r.width > 0 && r.height > 0 && r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight,
    hidden: cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity === 0, ring };
};
// A key's handler runs before Input.dispatchKeyEvent answers; two animation frames later the page has laid out
// and painted what it did. No timer (docs/CI.md "The timing lint").
const frames = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))));
async function press(b, k) { await b.key(k); await frames(b); return b.evaluate(focusNow); }
async function shot(b, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(SHOTS, `${name}.png`), Buffer.from(data, 'base64'));
}
// Subtitles first (docs/TV-FINDING-AND-PLAYER.md): Subtitles one Right from Play, Start over away from Audio.
const ROW = ['Pause', 'Subtitles', 'Audio', 'Back 10 seconds', 'Forward 10 seconds', 'Start over', 'Episodes', 'Quality', 'Next episode'];
// The row's names as the page gives them (Pause may read Play: the video never starts here).
const named = (f) => (f ? f.name.replace(/^Play$/, 'Pause').replace(/^Back 10$/, 'Back 10 seconds').replace(/^Forward 10$/, 'Forward 10 seconds') : null);

test('D1/D2: the arrows alone reach every player control, each visibly focused', { skip, timeout: 60000 }, async () => {
  const b = await tvPlayer();
  try {
    const names = await b.evaluate(() => [...document.querySelectorAll('.player .osd-buttons .osd-btn:not(.hidden)')]
      .map((el) => el.getAttribute('aria-label') || el.textContent.replace(/\s+/g, ' ').trim()));
    const row = names.map((n) => named({ name: n }));
    assert.deepEqual(row, ROW, 'the row this test walks');
    // Down from the scrub bar (where the controls open) lands on the row's first control.
    let f = await press(b, 'ArrowDown');
    assert.equal(named(f), 'Pause', 'Down reaches the row');
    await shot(b, '0-pause');
    const walked = [named(f)];
    for (let i = 1; i < ROW.length; i++) {
      f = await press(b, 'ArrowRight');
      walked.push(named(f));
      assert.equal(named(f), ROW[i], `Right from ${ROW[i - 1]} goes to ${ROW[i]} (went to ${f && f.name}); walked ${walked.join(' > ')}`);
      assert.ok(f.inView && !f.hidden, `${ROW[i]} is on screen when focused: ${JSON.stringify(f)}`);
      assert.ok(f.ring, `${ROW[i]} shows its focus`);
      assert.equal(f.count, 1, 'one control looks focused at a time');
      assert.ok(f.width >= 80 && f.height >= 80, `${ROW[i]} is a full-size target (${f.width}x${f.height})`);
      await shot(b, `${i}-${ROW[i].toLowerCase().replace(/\W+/g, '-')}`);
    }
    f = await press(b, 'ArrowRight');
    assert.equal(named(f), 'Next episode', 'Right at the end stays on Next episode');
    for (let i = ROW.length - 2; i >= 0; i--) {
      f = await press(b, 'ArrowLeft');
      assert.equal(named(f), ROW[i], `Left goes back to ${ROW[i]} (went to ${f && f.name})`);
    }
    // Up from a control on the right reaches the scrub bar; Down comes back to that same control.
    for (const at of ['Subtitles', 'Next episode']) {
      while (named(f) !== at) f = await press(b, 'ArrowRight');
      f = await press(b, 'ArrowUp');
      assert.equal(f.name, 'Playback position', `Up from ${at} reaches the scrub bar`);
      f = await press(b, 'ArrowDown');
      assert.equal(named(f), at, `Down from the scrub bar returns to ${at}`);
    }
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
});

test('D3: OK on Next episode and Subtitles works; Back closes the menu, then the player', { skip, timeout: 60000 }, async () => {
  const b = await tvPlayer();
  try {
    let f = await press(b, 'ArrowDown');
    while (named(f) !== 'Subtitles') { const was = f && f.name; f = await press(b, 'ArrowRight'); assert.notEqual(f && f.name, was, 'Right moves'); }
    await press(b, 'Enter');
    assert.ok(await b.evaluate(() => { const m = document.querySelector('.player .menu'); return !!m && !m.classList.contains('hidden') && m.getBoundingClientRect().height > 0; }),
      'Subtitles opens its menu');
    await shot(b, 'subs-menu');
    await press(b, 'Escape');
    f = await b.evaluate(focusNow);
    assert.equal(named(f), 'Subtitles', 'Back closes the menu and leaves the focus on Subtitles');
    while (named(f) !== 'Next episode') f = await press(b, 'ArrowRight');
    const asked = b.hls.length;
    await press(b, 'Enter');
    const until = Date.now() + 5000;
    while (!b.hls.slice(asked).includes(12) && Date.now() < until) await frames(b);
    assert.ok(b.hls.slice(asked).includes(12), `Next episode asks for episode 2 (asked: ${b.hls.join(',')})`);
    await press(b, 'Escape');
    await b.waitFor(() => !window.__tvHarness.player.active, { what: 'Back to close the player' });
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
});

test('D4: the focused Skip Intro pill stays on screen, where it showed', { skip, timeout: 60000 }, async () => {
  const b = await tvPlayer('intro');
  try {
    // The fixture's video never plays, so the page's own timeupdate is sent by hand (the playhead is 0, inside 0-50).
    await b.waitFor(() => {
      document.querySelector('.player video').dispatchEvent(new Event('timeupdate'));
      const p = document.querySelector('.player .skip-intro');
      return p && !p.classList.contains('hidden');
    }, { what: 'the Skip Intro pill' });
    await frames(b);
    const box = () => {
      const r = document.querySelector('.player .skip-intro').getBoundingClientRect();
      return [r.left, r.top, r.width, r.height].map(Math.round);
    };
    const before = await b.evaluate(box);
    assert.equal((await press(b, 'ArrowUp')).name, 'Playback position', 'the first Up goes to the scrub bar');
    const f = await press(b, 'ArrowUp');
    await shot(b, 'd4-skip-intro-focused');
    assert.equal(f && f.name, 'Skip Intro', 'the second Up reaches the pill');
    assert.ok(f.inView && !f.hidden && f.ring, `the focused pill shows on screen: ${JSON.stringify(f)}`);
    assert.deepEqual(await b.evaluate(box), before, 'the focus neither moves nor stretches the pill');
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally { await b.close(); }
});

test('D5: controls hidden, one OK on the selected Skip Intro pill skips', { skip, timeout: 60000 }, async () => {
  const b = await tvPlayer('intro');
  try {
    // (each page function names the pill itself: it runs in the page, not here)
    await b.waitFor(() => {
      document.querySelector('.player video').dispatchEvent(new Event('timeupdate'));
      return !document.querySelector('.player .skip-intro').classList.contains('hidden');
    }, { what: 'the Skip Intro pill' });
    const info = async () => { // the remote's Info key (457) puts the controls away
      for (const type of ['rawKeyDown', 'keyUp']) await b.send('Input.dispatchKeyEvent', { type, windowsVirtualKeyCode: 457, nativeVirtualKeyCode: 457 });
      await frames(b);
    };
    if (await b.evaluate(() => document.querySelector('.player').classList.contains('osd-on'))) await info();
    assert.equal(await b.evaluate(() => document.querySelector('.player').classList.contains('osd-on')), false, 'controls hidden');
    await b.waitFor(() => document.querySelector('.player .skip-intro').classList.contains('armed'), { what: 'the pill drawn selected after its first second' });
    await frames(b);
    const look = await b.evaluate(() => {
      const el = document.querySelector('.player .skip-intro'), r = el.getBoundingClientRect(), cs = getComputedStyle(el);
      return { inView: r.width > 0 && r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight,
        bg: cs.backgroundColor, ring: cs.boxShadow !== 'none', focused: el.classList.contains('is-focus') };
    });
    await shot(b, 'd5-skip-intro-selected');
    assert.ok(look.inView && look.ring && look.bg !== 'rgba(22, 22, 29, 0.86)', `drawn selected, on screen: ${JSON.stringify(look)}`);
    assert.equal(look.focused, false, 'selected, not the D-pad focus');
    await b.key('Enter');
    await frames(b);
    assert.equal(await b.evaluate(() => document.querySelector('.player .skip-intro').classList.contains('hidden')), true, 'one OK: the pill goes');
    const at = await b.evaluate(() => window.__tvHarness.player.now().now());
    assert.ok(Math.abs(at - 50) < 1, `one OK lands at the opening's end (50): ${at}`);
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally { await b.close(); }
});

test('TV retries a pending event playlist with no page errors', { skip, timeout: 60000 }, async () => {
  const b = await tvPlayer('pending playlist');
  try {
    await b.waitFor(() => performance.getEntriesByType('resource').some(r => r.name.endsWith('/seg0.ts'))
      || performance.getEntriesByType('resource').filter(r => r.name.endsWith('/index.m3u8')).length >= 2,
      { what: 'the same playlist requested again' });
    assert.deepEqual(b.hls, [11]);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('TV repeated encoder exits focus Try again without page errors', { skip, timeout: 60000 }, async () => {
  const b = await tvPlayer('encoder exits');
  try {
    await b.waitFor(() => !!document.querySelector('.modal .is-focus') ||
      performance.getEntriesByType('resource').filter(r => r.name.endsWith('/index.m3u8')).length >= 4,
      { what: 'retry card or uncapped fourth start' });
    assert.deepEqual(b.hls, [11, 11, 11]);
    assert.equal(await b.evaluate(() => document.querySelector('.modal .is-focus')?.textContent), 'Try again');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

require('./exit_save_browser.js')({ open: tvPlayer, tv: true, skip });

// Measure each focused row after the real CSS transition, including the season selector.
// The usual TV shadow extends past a button. A two-line episode needs the entire ring inside.
async function checkEpisodeFocus(b, index) {
  const layout = await b.evaluate(async () => {
    const menu = document.querySelector('.player .menu');
    const rows = [...menu.querySelectorAll('.menu-item')];
    const focused = menu.querySelector('.is-focus');
    await Promise.all(focused.getAnimations().map(a => a.finished));
    const rect = node => {
      const { top, bottom, height } = node.getBoundingClientRect();
      return { top, bottom, height };
    };
    return { index: rows.indexOf(focused), shadow: getComputedStyle(focused).boxShadow,
      menu: rect(menu), rows: rows.map(rect), text: rect(focused.lastElementChild) };
  });
  assert.equal(layout.index, index);
  const { rows, menu, text, shadow } = layout;
  const row = rows[index];
  // Ignore commas inside rgb() but reject a second, outward shadow or a blurred ring.
  const ring = shadow.replace(/rgba?\([^)]+\)/g, '').trim();
  assert.ok(ring.includes('inset'), 'the ring is inside the row');
  assert.equal(ring.replace('inset', '').trim(), '0px 0px 0px 4px', 'one 4px ring without an outer glow');
  assert.equal(rows.length, 5);
  assert.ok(rows.every(r => r.height === 96), 'equal heights including the season selector');
  assert.ok(row.top >= menu.top && row.bottom <= menu.bottom, 'the whole ring is visible');
  assert.ok(text.top > row.top + 4 && text.bottom < row.bottom - 4, 'both lines clear the ring');
  if (index) assert.ok(row.top - rows[index - 1].bottom >= 10, 'gap above focus');
  if (index + 1 < rows.length) assert.ok(rows[index + 1].top - row.bottom >= 10, 'gap below focus');
}

test('Episodes opens on the current row, changes season and hands Back to the row', { skip }, async () => {
  const b = await tvPlayer('resume episode');
  try {
    await press(b, 'ArrowDown');
    for (let i = 0; i < ROW.indexOf('Episodes'); i++) await press(b, 'ArrowRight');
    assert.equal((await b.evaluate(focusNow)).name, 'Episodes');
    assert.ok(!b.requests.some(r => r.path.endsWith('/episodes')));
    await press(b, 'Enter');
    await b.waitFor(() => document.querySelector('.menu [aria-current].is-focus'));
    await checkEpisodeFocus(b, 1);
    await shot(b, 'tv-episodes');
    assert.match((await b.evaluate(focusNow)).name, /S1 E1.*Now playing/);
    const expected = [/S1 E2.*Ready/, /S1 E3.*Get & play/, /S1 E4.*Not aired yet/];
    for (const [i, label] of expected.entries()) {
      assert.match((await press(b, 'ArrowDown')).name, label);
      await checkEpisodeFocus(b, i + 2);
    }
    for (let i = 0; i < 4; i++) await press(b, 'ArrowUp');
    await checkEpisodeFocus(b, 0);
    await press(b, 'Enter');
    await press(b, 'ArrowDown');
    await press(b, 'Enter');
    assert.match((await press(b, 'ArrowDown')).name, /S2 E1.*Not aired yet/);
    assert.equal((await press(b, 'Escape')).name, 'Episodes');
    await press(b, 'Enter');
    await b.waitFor(() => document.querySelector('.menu [aria-current].is-focus'));
    assert.match((await press(b, 'ArrowDown')).name, /S1 E2.*Ready/);
    await press(b, 'Enter');
    await b.waitFor(() => document.querySelector('.player .osd-top').textContent.includes('S1 E2'));
    await b.waitFor(() => performance.getEntriesByType('resource').some(r => r.name.includes('/api/media/12/hls?')),
      { what: 'E2 session request' });
    const request = b.requests.find(r => r.path === '/api/media/12/hls');
    assert.equal(new URLSearchParams(request.query).get('start'), '597.00', 'resume three seconds before the saved point');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// #109 at TV size: someone back after months opens Episodes to see where they were. E1 (playing) is past 95%, E2 is
// 40% in. The rows keep their one fixed height; E2's bar sits inside its row, the focus ring still clears the text,
// and no summary is drawn on the TV (docs/EPISODES.md "Bugfinder #109: watch marks in the player's list").
test('TV Episodes shows the show page\'s watch marks and progress inside the fixed rows', { skip }, async () => {
  const b = await tvPlayer('watch marks');
  try {
    await press(b, 'ArrowDown');
    for (let i = 0; i < ROW.indexOf('Episodes'); i++) await press(b, 'ArrowRight');
    await press(b, 'Enter');
    await b.waitFor(() => document.querySelector('.menu [aria-current].is-focus'));
    assert.match((await press(b, 'ArrowDown')).name, /S1 E2.*\d+ min left/);
    await checkEpisodeFocus(b, 2);
    await shot(b, 'tv-watch-marks');
    const got = await b.evaluate(() => {
      const rows = [...document.querySelectorAll('.player .menu .menu-item')];
      return { texts: rows.map(r => r.textContent.replace(/\s+/g, ' ').trim()), menu: document.querySelector('.player .menu').textContent,
        bars: rows.map((r) => {
          const bar = r.querySelector('.episode-bar');
          if (!bar) return null;
          const a = bar.getBoundingClientRect(), f = bar.firstChild.getBoundingClientRect(), row = r.getBoundingClientRect();
          return { share: f.width / a.width, height: Math.round(a.height), fill: getComputedStyle(bar.firstChild).backgroundColor,
            inside: a.top >= row.top && a.bottom <= row.bottom && a.left >= row.left && a.right <= row.right };
        }) };
    });
    assert.match(got.texts[1], /S1 E1.*Now playing/);
    assert.match(got.texts[2], /S1 E2.*14 min left/);
    assert.deepEqual(got.bars.map(Boolean), [false, false, true, false, false], 'a bar only on the started episode');
    const bar = got.bars[2];
    assert.ok(Math.abs(bar.share - 0.4) < 0.02 && bar.height >= 6 && bar.inside, JSON.stringify(bar));
    assert.equal(bar.fill, 'rgb(11, 11, 15)', 'on the focused (white) row the fill turns dark, like the tick');
    assert.ok(!got.menu.includes('Unspoken'), 'no summary on the TV');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
