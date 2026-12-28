'use strict';
// Circles that keep turning (docs/UI.md "Circles that keep turning"): a loading circle that stands still reads as a
// frozen app. base.css's Reduce Motion rule ran every animation once for 0.01 ms, so with that setting on each "I'm
// working" circle stood at rest, its arc at 12 o'clock. Here, in both settings, each circle's computed rotation is read
// at two moments 300 ms apart on the real page and must differ: the Get & play waiting screen, the player loading a
// film, and a busy button. The real web app in headless Chrome (tests/sheet_browser.js), every API answered here,
// Reduce Motion set through CDP (Emulation.setEmulatedMedia), the animation clock left running.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/circle_turns_browser.cjs
// Fail-before: CS_STATIC_DIR=<the base tree's app/static> node --test tests/circle_turns_browser.cjs (the Reduce
// Motion cases fail there; the others pass, which shows the circles already turned with the setting off).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';

// The waiting screen: a download going as it should (tests/wait_slow_line_browser.cjs's row).
const WAIT_ID = 'tt9000002';
const HASH = 'c'.repeat(40);
const film = (id) => ({ id, kind: 'movie', title: 'Sandbox Film', year: '2020', description: 'A synthetic film.',
  poster: null, backdrop: null, rating: '', runtime: '100 min', genres: [], cast: [], directors: [], country: '',
  popularity: 5, adult: false, trailer: null, episodes: [], disambiguator: null });
const GOING = { hash: HASH, name: 'Sandbox.Film.2020.1080p.mkv', title: 'Sandbox Film', progress: 0.12, size: 2e9,
  season: null, seasons: [], episodes: [], stream: null, added_by: null, phase: 'downloading', label: 'Downloading',
  dlspeed: 4e6, wait: { stage: 'downloading', connected: true, peers: 6, age: 40 } };
const none = { local: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };

// The player: a film in the library whose stream never answers, so the stage stays loading
// (tests/d49_subs_above_controls_browser.cjs's answers).
const OWN_ID = 'tt0000042';
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9,
  browser_playable: true, mime: 'video/mp4' };

const ANSWERS = {
  [`/api/entertainment/title/movie/${WAIT_ID}`]: film(WAIT_ID),
  [`/api/entertainment/availability/movie/${WAIT_ID}`]: { ...none, downloads: [GOING] },
  [`/api/torrents/${HASH}/resume`]: { ok: true },
  [`/api/entertainment/title/movie/${OWN_ID}`]: film(OWN_ID),
  [`/api/entertainment/availability/movie/${OWN_ID}`]: { ...none, downloads: [],
    local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }] },
  '/api/media/42/playback-info': { audio: [], language: 'en', subtitle_streams: [], downloading: false },
  '/api/media/42/subtitles': [],
  '/api/media/42/hls': () => new Promise(() => {}),
  '/api/playback/42': { position: 0, duration: 0 },
};
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';

// The circle's angle now, in degrees, from its computed transform (a rotate() animation computes to a matrix), with
// whether it is drawn at all.
const angle = (sel) => {
  const n = document.querySelector(sel);
  if (!n) return null;
  const cs = getComputedStyle(n);
  const m = /matrix\(([^)]+)\)/.exec(cs.transform);
  const [a, b] = m ? m[1].split(',').map(Number) : [1, 0];
  return { deg: Math.round(Math.atan2(b, a) * 180 / Math.PI * 10) / 10, opacity: cs.opacity, shown: n.offsetWidth > 0 };
};

async function turns(b, sel, what) {
  const first = await b.evaluate(angle, sel);
  const t0 = await b.evaluate(() => performance.now());
  await b.waitFor((t) => performance.now() > t + 300, { what: 'a moment' }, t0);
  const second = await b.evaluate(angle, sel);
  assert.ok(first?.shown && second?.shown && first.opacity !== '0', `${what}: the circle is drawn (${JSON.stringify(first)})`);
  assert.notEqual(second.deg, first.deg, `${what}: the circle turns (${first.deg}° then ${second.deg}°)`);
}

async function page(reduce, fn) {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: ANSWERS,
    storage: { 'clearstream.rights.sbx-member': '1' }, timeout: 30000 });
  try {
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: reduce ? 'reduce' : 'no-preference' }] });
    assert.equal(await b.evaluate(() => matchMedia('(prefers-reduced-motion: reduce)').matches), reduce, 'the setting took');
    await fn(b);
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
}

const press = async (b, id) => {
  await b.open(`#/title/movie/${id}`);
  await b.waitFor((sel) => document.querySelector(sel) && !document.querySelector(sel).classList.contains('is-pending'),
    { what: 'the Play button' }, PRIMARY);
  await b.click(PRIMARY);
};

for (const reduce of [false, true]) {
  const setting = reduce ? 'Reduce Motion on' : 'Reduce Motion off';

  test(`${setting}: the Get & play waiting screen's circle turns`, { skip }, async () => {
    await page(reduce, async (b) => {
      await press(b, WAIT_ID);
      const sel = '#player-dialog[open] .prep-body .player-spinner';
      await b.waitFor((s) => !!document.querySelector(s), { what: 'the waiting screen' }, sel);
      await turns(b, sel, 'waiting screen');
    });
  });

  test(`${setting}: the player's loading circle turns`, { skip }, async () => {
    await page(reduce, async (b) => {
      await press(b, OWN_ID);
      const sel = '#player-dialog[open] .player-stage.is-loading:not(.is-preparing) > .player-spinner';
      await b.waitFor((s) => !!document.querySelector(s), { what: 'the loading player' }, sel);
      await turns(b, sel, 'player');
    });
  });

  test(`${setting}: a busy button's circle turns`, { skip }, async () => {
    await page(reduce, async (b) => {
      await b.open('#/home');
      // The markup pressing() (app.js) gives a button while its press waits.
      await b.evaluate(() => {
        const btn = document.createElement('button');
        btn.className = 'btn btn-primary';
        btn.setAttribute('aria-busy', 'true');
        btn.innerHTML = '<span class="btn-spinner" aria-hidden="true"></span><span>Starting…</span>';
        btn.id = 'busy-test';
        document.body.append(btn);
        return true;
      });
      await turns(b, '#busy-test .btn-spinner', 'button');
    });
  });
}
