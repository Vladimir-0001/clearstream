'use strict';
// #881 r2 (the desk; docs/PLAY-NOW.md "12-24: one soft box"): the Box look in the real player, at the phone sizes the
// family uses and a desktop, with Small, Medium and Large. A long cue that wraps:
// - the box hugs the drawn words (Range rects of the text, not the spans: a wrapped span is as wide as the layer);
// - the Up next card and Skip Intro never paint over the words, controls up or hidden. The one allowed case: with the
//   controls up on a short landscape screen the words' lift stops 8 px under the top, and the card covers their foot
//   until the controls hide;
// - with Subtitle look open, the live words stand above the menu, or else sit under it (z-index 1), so every choice
//   stays readable.
//   The same with 4+ tracks on a landscape phone when the picker is only opened, not picked (#881 R1 A).
// - the words rise for the card only while it shows: under the screen lock or with a menu open it is hidden, and the
//   words stay where they stand without it (#881 R1 nit).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/sub_box_player.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: '', poster: null, backdrop: null, genres: [], cast: [], directors: [], episodes: [], runtime: '112 min' };
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, browser_playable: true, mime: 'video/mp4' };
const OWNED = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const VTT = 'WEBVTT\n\n00:00:00.000 --> 00:00:09.000\nI told you already, I was at the station waiting for the last train home,\nand nobody came, not the driver, not the guard,\nso I walked.\n';
const ANSWERS = {
  [`/api/entertainment/title/movie/${FILM.id}`]: FILM, [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
  '/api/media/42/playback-info': { audio: [], language: 'en', subtitle_streams: [{ index: 2, language: 'eng' }], downloading: false },
  '/api/media/42/subtitles': [{ id: 's0', label: 'English', language: 'eng' }],
  '/api/media/42/subtitles/s0.vtt': text(VTT, 'text/vtt'),
  '/api/media/42/hls': () => new Promise(() => {}),
  '/api/playback/42': { position: 0, duration: 0 },
  '/api/auth/language': (req) => ({ authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false, language: 'en', languages: ['en'], subtitle_look: req.body.subtitle_look }),
};
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const subsBtn = () => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles');
const pick = (label) => [...document.querySelectorAll('#player-dialog .player-menu[aria-label="Subtitles"] > *')].find((n) => n.textContent.trim() === label).click();

// The layer's box, the drawn words' extent (Range rects of its text) and its padding.
function measure() {
  const r = (n) => { if (!n || n.hidden) return null; const x = n.getBoundingClientRect(); return { left: x.left, top: x.top, right: x.right, bottom: x.bottom }; };
  const subs = document.querySelector('#player-dialog .player-subs');
  const walk = document.createTreeWalker(subs, NodeFilter.SHOW_TEXT);
  const rects = [];
  for (let t; (t = walk.nextNode());) { const range = document.createRange(); range.selectNodeContents(t); rects.push(...[...range.getClientRects()].filter((q) => q.width > 1)); }
  const s = getComputedStyle(subs);
  return { subs: r(subs), left: Math.min(...rects.map((q) => q.left)), right: Math.max(...rects.map((q) => q.right)), lines: rects.length,
    padL: parseFloat(s.paddingLeft), padR: parseFloat(s.paddingRight), z: s.zIndex,
    up: r(document.querySelector('#player-dialog .player-upnext')), skip: r(document.querySelector('#player-dialog .player-skipintro')) };
}
const overlap = (a, b) => a && b && !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);

for (const size of ['320x568', '568x320', '360x640', '640x360', '390x844', '844x390', '667x375', '1280x800']) {
  const [width, height] = size.split('x').map(Number);
  const phone = width < 1000;
  test(`Box in the player, ${size}: hugs a wrapped cue in s/m/l, clear of Up next and Skip Intro, choices readable under Subtitle look`, { skip }, async () => {
    const b = await launch({ answers: ANSWERS, viewport: { width, height } });
    try {
      if (phone) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .btn-primary:not(.is-pending)'), { what: 'Play' });
      await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').click());
      await b.waitFor((f) => { const n = eval(`(${f})`)(); return n && !n.hidden; }, { what: 'the Subtitles button' }, `${subsBtn}`);
      await b.evaluate((f) => eval(`(${f})`)().click(), `${subsBtn}`);
      await b.evaluate((f, l) => eval(`(${f})`)(l), `${pick}`, 'English');
      await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent.includes('walked'), { what: 'the cue' });

      for (const look of ['s-box', 'm-box', 'l-box']) {
        await b.evaluate((l) => { document.documentElement.dataset.sub = l; }, look);
        await wait(300);
        const m = await b.evaluate((f) => eval(`(${f})`)(), `${measure}`);
        const gapL = m.left - m.subs.left, gapR = m.subs.right - m.right;
        assert.ok(m.lines >= 3, `${look}: the cue wraps (${m.lines} lines)`);
        // Before: the box stood at its cap with 20-157 px of empty black beside a wrapped cue.
        for (const [side, gap, pad] of [['left', gapL, m.padL], ['right', gapR, m.padR]]) {
          assert.ok(gap >= pad - 1 && gap <= pad + 2, `${look}: the box hugs the words on the ${side}: ${gap.toFixed(1)} px for ${pad.toFixed(1)} px of padding`);
        }
      }

      await b.evaluate(() => { document.documentElement.dataset.sub = 'm-box'; });
      for (const which of ['upnext', 'skipintro']) {
        for (const controls of ['up', 'hidden']) {
          const was = await b.evaluate((w, c) => {
            const stage = document.querySelector('#player-dialog .player-stage');
            const before = stage.className;
            // The fixture holds HLS open. During a stall the wait message hides both cards.
            // Exercise the visible cards here. d49 checks the stall itself.
            stage.classList.remove('is-loading');
            document.querySelector(`#player-dialog .player-${w}`).hidden = false;
            // #203: keyboard focus left on the Subtitles button by the pick keeps the controls up (and now the words
            // above them): hidden means no focus there too.
            if (c === 'hidden') document.activeElement?.blur?.(), stage.className = 'player-stage';
            else if (!/is-(active|paused)/.test(stage.className)) stage.classList.add('is-active');
            return before;
          }, which, controls);
          await wait(700);
          const m = await b.evaluate((f) => eval(`(${f})`)(), `${measure}`);
          const aside = which === 'upnext' ? m.up : m.skip;
          const what = `${which}, controls ${controls}`;
          assert.ok(m.subs.top >= 7, `${what}: the words stay on the screen (top ${m.subs.top})`);
          if (overlap(m.subs, aside)) {
            // Only where there is no room: controls up and the words' lift stopped 8 px under the top.
            assert.ok(controls === 'up' && m.subs.top <= 9, `${what}: the card paints over the words (${JSON.stringify(m.subs)} vs ${JSON.stringify(aside)})`);
          }
          await b.evaluate((w, c0) => { document.querySelector('#player-dialog .player-stage').className = c0; document.querySelector(`#player-dialog .player-${w}`).hidden = true; }, which, was);
          await wait(400);
        }
      }

      await b.evaluate((f) => eval(`(${f})`)().click(), `${subsBtn}`);
      await b.evaluate((f, l) => eval(`(${f})`)(l), `${pick}`, 'Subtitle look…');
      await b.waitFor(() => document.querySelector('#player-dialog .player-menu .sub-look'), { what: 'Subtitle look' });
      await b.evaluate(() => document.querySelector('#player-dialog .sub-look input[value$="box"]')?.click());
      await wait(500);
      const menu = await b.evaluate(() => {
        const subs = document.querySelector('#player-dialog .player-subs').getBoundingClientRect();
        const hit = (q) => !(q.right <= subs.left || q.left >= subs.right || q.bottom <= subs.top || q.top >= subs.bottom);
        return { z: getComputedStyle(document.querySelector('#player-dialog .player-subs')).zIndex,
          covered: [...document.querySelectorAll('#player-dialog .sub-look label')].filter((l) => hit(l.getBoundingClientRect())).map((l) => l.textContent.trim()) };
      });
      // The words don't take clicks (pointer-events:none), so elementFromPoint can't see them: rects and paint order.
      // Before: the words (z 3) painted over the full-width menu's choices (its controls are z 2).
      assert.ok(menu.covered.length === 0 || menu.z === '1', `Subtitle look: the live words cover ${menu.covered.join(', ')} at z-index ${menu.z}`);
      assert.deepEqual(await b.errors(), [], 'no console error');
    } finally {
      await b.close();
    }
  });
}

// #881 R1 (desk, should-fix A): with 4+ subtitle tracks on a landscape phone the menu already stands at its max-height,
// so swapping "Subtitle look…" for the look picker fires no resize, and the film is paused, so no cue changes either.
// Opening the picker alone (no look picked) must already keep the live words off its choices.
const TRACKS = ['English', 'English (SDH)', 'Spanish', 'French', 'German', 'Italian'];
const MANY = { ...ANSWERS,
  '/api/media/42/playback-info': { audio: [], language: 'en', subtitle_streams: TRACKS.map((_, i) => ({ index: i + 2, language: 'eng' })), downloading: false },
  '/api/media/42/subtitles': TRACKS.map((label, i) => ({ id: `s${i}`, label, language: 'eng' })),
};
for (const size of ['844x390', '568x320', '667x375']) {
  const [width, height] = size.split('x').map(Number);
  test(`Subtitle look opened, not picked, ${size} with ${TRACKS.length} tracks: the live words keep off its choices`, { skip }, async () => {
    const b = await launch({ answers: MANY, viewport: { width, height } });
    try {
      await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .btn-primary:not(.is-pending)'), { what: 'Play' });
      await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').click());
      await b.waitFor((f) => { const n = eval(`(${f})`)(); return n && !n.hidden; }, { what: 'the Subtitles button' }, `${subsBtn}`);
      await b.evaluate(() => { document.documentElement.dataset.sub = 'm-box'; });
      await b.evaluate((f) => eval(`(${f})`)().click(), `${subsBtn}`);
      await b.evaluate((f, l) => eval(`(${f})`)(l), `${pick}`, 'English');
      await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent.includes('walked'), { what: 'the cue' });
      await wait(400);
      await b.evaluate((f) => eval(`(${f})`)().click(), `${subsBtn}`);
      await wait(300);
      const atMax = await b.evaluate(() => { const m = document.querySelector('#player-dialog .player-menu[aria-label="Subtitles"]'); return m.scrollHeight > m.clientHeight; });
      assert.ok(atMax, `${size}: ${TRACKS.length} tracks fill the menu to its max-height (the case under test)`);
      await b.evaluate((f, l) => eval(`(${f})`)(l), `${pick}`, 'Subtitle look…');
      await b.waitFor(() => document.querySelector('#player-dialog .player-menu .sub-look'), { what: 'Subtitle look' });
      await wait(500);
      const menu = await b.evaluate(() => {
        const layer = document.querySelector('#player-dialog .player-subs'), subs = layer.getBoundingClientRect();
        const hit = (q) => !(q.right <= subs.left || q.left >= subs.right || q.bottom <= subs.top || q.top >= subs.bottom);
        return { z: getComputedStyle(layer).zIndex, checked: document.querySelectorAll('#player-dialog .sub-look input:checked').length,
          covered: [...document.querySelectorAll('#player-dialog .sub-look label')].filter((l) => hit(l.getBoundingClientRect())).map((l) => l.textContent.trim()) };
      });
      assert.ok(menu.checked >= 1, 'the picker opened with the current look checked, nothing picked');
      // Before: the words stayed at z 3 over the look choices until a different look was picked.
      assert.ok(menu.covered.length === 0 || menu.z === '1', `${size}: the live words cover ${menu.covered.join(', ')} at z-index ${menu.z}`);
      assert.deepEqual(await b.errors(), [], 'no console error');
    } finally {
      await b.close();
    }
  });
}

// #881 R1 (desk, nit): the lift keyed only on [hidden], so under the screen lock (display:none) or with a menu open
// (visibility:hidden) the words still stood a card's height (+8 px) up, over nothing.
for (const size of ['844x390', '667x375']) { // landscape: in portrait the words sit by the picture strip, clear of the card
  const [width, height] = size.split('x').map(Number);
  test(`Box in the player, ${size}: the words rise for Up next only while the card shows`, { skip }, async () => {
    const b = await launch({ answers: ANSWERS, viewport: { width, height } });
    try {
      await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .btn-primary:not(.is-pending)'), { what: 'Play' });
      await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').click());
      await b.waitFor((f) => { const n = eval(`(${f})`)(); return n && !n.hidden; }, { what: 'the Subtitles button' }, `${subsBtn}`);
      await b.evaluate((f) => eval(`(${f})`)().click(), `${subsBtn}`);
      await b.evaluate((f, l) => eval(`(${f})`)(l), `${pick}`, 'English');
      await b.waitFor(() => document.querySelector('#player-dialog .player-subs')?.textContent.includes('walked'), { what: 'the cue' });
      // #203: blur too, or the focus the pick leaves on the Subtitles button keeps the controls (and the words) up.
      await b.evaluate(() => { document.documentElement.dataset.sub = 'm-box'; document.activeElement?.blur?.(); document.querySelector('#player-dialog .player-stage').className = 'player-stage'; });
      const bottom = async (set, ...args) => {
        await b.evaluate(set, ...args);
        await wait(700);
        return b.evaluate(() => document.querySelector('#player-dialog .player-subs').getBoundingClientRect().bottom);
      };
      const menu = '#player-dialog .player-menu[aria-label="Subtitles"]';
      const alone = await bottom(() => {});
      const lifted = await bottom(() => { document.querySelector('#player-dialog .player-upnext').hidden = false; });
      assert.ok(alone - lifted >= 20, `${size}: the card lifts the words (${alone} -> ${lifted})`);
      const locked = await bottom(() => document.querySelector('#player-dialog').classList.add('is-locked'));
      assert.ok(Math.abs(locked - alone) <= 1, `${size}: under the screen lock the card is gone, the words stay down (${locked} vs ${alone})`);
      await bottom(() => document.querySelector('#player-dialog').classList.remove('is-locked'));
      const menuAlone = await bottom((m) => { document.querySelector('#player-dialog .player-upnext').hidden = true; document.querySelector(m).hidden = false; }, menu);
      const menuCard = await bottom(() => { document.querySelector('#player-dialog .player-upnext').hidden = false; });
      assert.ok(Math.abs(menuCard - menuAlone) <= 1, `${size}: with a menu open the card steps aside, the words stay down (${menuCard} vs ${menuAlone})`);
      assert.deepEqual(await b.errors(), [], 'no console error');
    } finally {
      await b.close();
    }
  });
}
