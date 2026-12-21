'use strict';
// Day 39, D-pad reach sweep (docs/TV-FINDING-AND-PLAYER.md "D-pad reach sweep"). The owner found the player's P0
// before we did (#585: nothing right of the control row's gap could be reached), so this goes after that whole class
// of bug: every TV screen, walked with the arrow keys only, in headless Chrome at 1920x1080 (the projector's page).
//
// On each screen an in-page walker presses the arrows through the app's own key handler, breadth first from where the
// screen opens. Before each step it puts the screen back as it opened (every page and rail scrolled home and the first
// control of every group focused once, then the remembered spots forgotten) and replays the shortest key path found so far,
// so what it finds is reachable from a fresh screen with the keys alone. It then asserts:
//   - every focusable control on the screen (`.f`, visible) can be reached;
//   - each one, focused, shows it (its look changes with .is-focus), is on screen, is the only one focused, and isn't
//     hidden;
//   - Left/Right never jumps from one row (data-group) to another, the #585 class: a wide gap in a row let pickNext
//     pick something in another row. Past a row's end the focus stays put. The only allowed sideways crossings are
//     panels that sit side by side on purpose (the keyboard beside the search results or the sign-in fields:
//     SIDE_BY_SIDE in the walker);
//   - Back (a real Escape) gets you out: it closes the dialog or menu, leaves the screen, or on a first screen asks
//     "Exit Clearstream?", whose own Back closes it again.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d39_tv_dpad_reach_browser.cjs. Skipped without Chrome or Chromium.
// CS_TV_SHOTS=<dir> saves a screenshot of each screen as it opens; CS_TV_REACH_OUT=<file> writes the full report.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const WWW = path.join(__dirname, '..', 'apps', 'tv-web', 'www');
const SHOTS = process.env.CS_TV_SHOTS || '';
const OUT = process.env.CS_TV_REACH_OUT || '';
// The page reaches the app's own parts the way apps/tv-web/tests/tv_harness.js does (hooks added to app.js as served).
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { player: player, nav: nav, lib: lib, focus: focus, focusables: focusables, groupOf: groupOf,\n'
  + '    show: show, back: back, openTab: openTab, openModal: openModal, closeModal: closeModal, activate: activate,\n'
  + '    openTitle: openTitle, entryFromLib: entryFromLib, screens: screens, stack: stack, get modal() { return modal; } };\n';
// The player's Up next card and end card are its own (inside its closure): two calls open them as playback would.
const PLAYER_MARKER = '    function showUpnext(';
const PLAYER_HOOK = '    P.__upnext = () => showUpnext(); P.__end = () => { s.finished = s.seq; endCard(); }; P.__s = () => s;\n';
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
        assert.equal(app.split(PLAYER_MARKER).length, 2, 'app.js has showUpnext once');
        body = Buffer.from(app.replace(BOOT_MARKER, HOOK + BOOT_MARKER).replace(PLAYER_MARKER, PLAYER_HOOK + PLAYER_MARKER));
      }
      out[route] = text(body, TYPES[path.extname(full)] || 'application/octet-stream');
    }
  };
  walk(WWW);
  return out;
}

// A library with enough of everything to fill every row and grid: eight films (one with two versions), a show with
// one season and a show with two.
const FILM_NAMES = ['Arrival', 'Brick', 'Contact', 'Drive', 'Elysium', 'Fargo', 'Gattaca', 'Kilnfire'];
const film = (i) => {
  const name = FILM_NAMES[i], year = 1990 + i, id = `tt10000${i}`;
  const versions = i === 0 ? 2 : 1;
  return { kind: 'movie', name, year, title: { id, title: name, year, kind: 'movie' },
    files: Array.from({ length: versions }, (_, k) => ({ media: { id: 100 + i * 10 + k, title: name, kind: 'video', mtime: 1,
      rel_path: `${name} (${year})/${name}${k ? ' 2160p' : ''}.mkv`, size: 1 } })) };
};
const EP = (base, show, season, ep) => ({ season, episodes: [ep], media: { id: base + season * 10 + ep, mtime: 1,
  title: `${show} S0${season}E0${ep}`, kind: 'video', rel_path: `${show}/Season 0${season}/${show} S0${season}E0${ep}.mkv`, size: 1 } });
const SHOW = { kind: 'series', name: 'Sandbox Show', year: 2020, title: { id: 'tt0000002', title: 'Sandbox Show', year: 2020, kind: 'series' },
  files: [EP(0, 'Sandbox Show', 1, 1), EP(0, 'Sandbox Show', 1, 2), EP(0, 'Sandbox Show', 1, 3)] }; // media 11-13, as d39
const SHOW2 = { kind: 'series', name: 'Second Show', year: 2021, title: { id: 'tt0000003', title: 'Second Show', year: 2021, kind: 'series' },
  files: [EP(200, 'Second Show', 1, 1), EP(200, 'Second Show', 1, 2), EP(200, 'Second Show', 2, 1), EP(200, 'Second Show', 2, 2)] };
const FILMS = FILM_NAMES.map((_, i) => film(i));
const ITEMS = [...FILMS, SHOW, SHOW2];
const OUTSIDE = (i, kind) => ({ id: `tt90000${i}`, title: `Outside ${i}`, year: 2000 + i, kind });
const RESUME = [
  { media: { id: 100, title: 'Arrival', mtime: 1 }, position: 600, duration: 6000, played_at: 20,
    display: { kind: 'movie', title: 'Arrival', title_id: 'tt100000' } },
  { media: { id: 12, title: 'Sandbox Show S01E02', mtime: 1 }, position: 300, duration: 1320, played_at: 10,
    display: { kind: 'series', title: 'Sandbox Show', subtitle: 'S1 E2', title_id: 'tt0000002' } },
];
// Two audio tracks (Audio shows), a conversion the NAS can lower (Quality shows), text subtitles (Subtitles shows).
const INFO = { mode: 'transcode', duration: 1320, audio: [{ language: 'eng', default: true }, { language: 'spa' }], convertible: true, downloading: null };
const SUBS = [{ id: 's1', language: 'eng', title: 'English', label: 'English' }]; // the shape app/routers/media.py sends
const never = () => new Promise(() => {});
const PLAYLIST = '#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:4.0,\nseg0.ts\n';

async function tv(resume = RESUME) {
  const answers = {
    ...files(),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: ITEMS, total: ITEMS.length },
    '/api/playback': resume,
    '/api/playback/next-up': [],
    '/api/entertainment/watchlist': [FILMS[1].title, SHOW2.title],
    '/api/entertainment/recommendations': { for_you: [1, 2, 3].map((i) => OUTSIDE(i, 'movie')), explore: [4, 5].map((i) => OUTSIDE(i, 'series')) },
    '/api/entertainment/catalog': { items: [] },
    '/api/auth/tv/people': { people: [{ id: 1, name: 'viewer', current: true }, { id: 2, name: 'sbx-kid' }, { id: 3, name: 'sbx-grown', asks: true, pin: true }] },
    '/api/auth/device/start': { device_code: 'd', user_code: 'ABCD-EFGH', verification_uri: 'http://clearstream.test/link',
      verification_uri_complete: 'http://clearstream.test/link?code=ABCD-EFGH', interval: 600, expires_in: 900 },
  };
  for (const ep of [...SHOW.files, ...SHOW2.files]) {
    const id = ep.media.id, show = ep === SHOW.files[ep.episodes[0] - 1] ? SHOW : SHOW2;
    const at = show.files.indexOf(ep), nxt = show.files[at + 1];
    answers[`/api/media/${id}/playback-info`] = INFO;
    answers[`/api/media/${id}/subtitles`] = SUBS;
    answers[`/api/media/${id}/display`] = { kind: 'series', subtitle: `S${ep.season} E${ep.episodes[0]}`,
      next: nxt ? { media_id: nxt.media.id, season: nxt.season, episode: nxt.episodes[0] } : null };
    answers[`/api/media/${id}/hls`] = { session: `s${id}`, playlist: `/api/media/hls/s${id}/index.m3u8`, start: 0, timeline: 'event' };
    answers[`/api/media/hls/s${id}/index.m3u8`] = text(PLAYLIST, 'application/vnd.apple.mpegurl');
    answers[`/api/media/hls/s${id}/seg0.ts`] = never;
    answers[`/api/playback/${id}`] = { position: 0, duration: 0 };
  }
  const b = await launch({ answers, staticDir: WWW, viewport: { width: 1920, height: 1080 },
    storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }) } });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => window.__tvHarness && window.__tvHarness.lib.byMedia && window.__tvHarness.lib.byMedia[11]
      && document.querySelector('.screen.home.active .card'), { what: 'the TV app to load its library and Home' });
    // No transitions or animations: every step is measured where it lands.
    await b.evaluate(() => {
      const st = document.createElement('style');
      st.textContent = '*,*::before,*::after{transition:none!important;animation:none!important}';
      document.head.appendChild(st);
    });
    await b.evaluate(WALKER);
    return b;
  } catch (e) {
    if (b.unanswered.length) console.error(`unanswered: ${[...new Set(b.unanswered)].join(", ")}`);
    await b.close();
    throw e;
  }
}

// The walker, defined in the page (window.__reach). Synchronous: a key press runs the app's whole keydown handler.
function WALKER() {
  const H = window.__tvHarness;
  const name = (el) => {
    if (!el) return null;
    const own = el.getAttribute('aria-label') || el.textContent.replace(/\s+/g, ' ').trim() || el.className;
    const g = H.groupOf(el);
    const where = g ? (g.getAttribute('data-row') || String(g.className).split(' ')[0] || 'group') : '-';
    return `${where}: ${own}`.slice(0, 90);
  };
  const key = (k) => {
    document.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }));
    document.dispatchEvent(new KeyboardEvent('keyup', { key: k, bubbles: true }));
  };
  // What the focus looks like: the element's and its descendants' styles that can show it.
  const look = (el) => [el, ...el.querySelectorAll('*')].slice(0, 40).map((n) => {
    const cs = getComputedStyle(n);
    return [cs.boxShadow, cs.backgroundColor, cs.backgroundImage, cs.color, cs.transform, cs.outlineStyle, cs.outlineWidth,
      cs.display, cs.visibility, cs.opacity, cs.borderColor].join('|');
  }).join('#');
  const check = (el) => {
    const bad = [];
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0 && r.left >= -1 && r.top >= -1 && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1)) {
      bad.push(`off screen (${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)})`);
    }
    if (el.checkVisibility && !el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) bad.push('hidden');
    const n = document.querySelectorAll('.is-focus').length;
    if (n !== 1) bad.push(`${n} controls look focused`);
    const on = look(el);
    el.classList.remove('is-focus');
    const off = look(el);
    el.classList.add('is-focus');
    if (on === off) bad.push('no visible focus');
    // The middle of a focused control is the control (or inside it): nothing sits over it.
    const cx = Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2)), cy = Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2));
    const top = document.elementFromPoint(cx, cy);
    if (top && !el.contains(top) && !top.contains(el)) bad.push(`covered by ${String(top.className || top.tagName).slice(0, 40)}`);
    return bad;
  };
  // Controls are known by their place in the screen's focus order, not as elements: reopening a menu builds new ones.
  window.__reach = function (opts) {
    opts = opts || {};
    const layer = H.nav.layer;
    const list = () => H.focusables(layer);
    const at = (i) => list()[i];
    const idx = (el) => list().indexOf(el);
    const start = idx(H.nav.current);
    const total = list().length;
    const restore = typeof window.__restore === 'function' ? window.__restore : null;
    const reset = () => {
      if (H.nav.layer !== layer && restore) restore();
      if (H.nav.layer !== layer) return false;
      // Scroll each page and rail back to its start, as a fresh visit would have it: focusing a tab
      // above a page does not scroll the page, so a walk would otherwise start from wherever the last
      // walk left it.
      Array.from(layer.querySelectorAll('*')).filter((n) => n._follow).forEach((n) => {
        const first = H.focusables(n)[0];
        if (first) H.focus(first);
      });
      const groups = [];
      list().forEach((el) => { const g = H.groupOf(el); if (g && groups.indexOf(g) < 0) groups.push(g); });
      groups.forEach((g) => { const first = H.focusables(g)[0]; if (first) H.focus(first); });
      H.nav.memory = new WeakMap();
      H.focus(at(start));
      return idx(H.nav.current) === start;
    };
    // Two panels that sit side by side on purpose, where Left/Right is the way across (their heights overlap,
    // so this is not the #585 class): the on-screen keyboard and the search results, and the keyboard and the
    // fields beside it on the sign-in and profile-key screens.
    const SIDE_BY_SIDE = [['osk', 'cards-grid'], ['osk', 'signin-left']];
    const groupName = (el) => { const g = H.groupOf(el); return g ? (g.className || '').split(' ')[0] : ''; };
    const beside = (a, b) => SIDE_BY_SIDE.some(([x, y]) => (groupName(a) === x && groupName(b) === y) || (groupName(a) === y && groupName(b) === x));
    const paths = new Map([[start, []]]);
    const queue = [start];
    const jumps = [], leaves = [], replays = [], badFocus = [];
    const dirs = ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'];
    let steps = 0;
    while (queue.length && steps < (opts.maxSteps || 4000)) {
      const node = queue.shift();
      const p = paths.get(node);
      for (const d of dirs) {
        steps++;
        if (!reset()) { replays.push(`could not put the screen back before ${name(at(node))} ${d}`); continue; }
        p.forEach(key);
        if (H.nav.layer !== layer || idx(H.nav.current) !== node) { replays.push(`${p.join(' ')} reached ${name(H.nav.current)}, not ${name(at(node))}`); continue; }
        const from = H.nav.current;
        key(d);
        const now = H.nav.current;
        if (H.nav.layer !== layer) { leaves.push(`${d} from ${name(from)} left the screen`); continue; }
        if (!now || now === from) continue;
        const i = idx(now);
        if (i < 0) { leaves.push(`${d} from ${name(from)} went to ${name(now)}, not one of the screen's controls`); continue; }
        if ((d === 'ArrowLeft' || d === 'ArrowRight') && H.groupOf(now) !== H.groupOf(from) && !beside(from, now)) {
          jumps.push({ from: name(from), to: name(now), dir: d });
        }
        if (!paths.has(i)) {
          paths.set(i, p.concat([d]));
          queue.push(i);
        }
      }
    }
    const names = list().map(name);
    for (const i of paths.keys()) {
      if (!reset()) { badFocus.push(`${names[i]}: could not put the screen back to check it`); continue; }
      const el = at(i);
      H.focus(el);
      const bad = check(el);
      if (bad.length) badFocus.push(`${name(el)}: ${bad.join('; ')}`);
    }
    reset();
    const dedupe = (a) => a.filter((x, i) => a.findIndex((y) => JSON.stringify(y) === JSON.stringify(x)) === i);
    return {
      controls: total, reached: paths.size, steps,
      unreached: names.filter((_, i) => !paths.has(i)),
      badFocus, jumps: dedupe(jumps), leaves: dedupe(leaves), replays: replays.slice(0, 10),
      longest: Math.max(...[...paths.values()].map((x) => x.length)),
    };
  };
  // Where the app is: the top screen, the open dialog, the player's menu and cards.
  window.__where = function () {
    const top = H.stack[H.stack.length - 1];
    const vis = (sel) => { const e = document.querySelector(sel); return !!e && !e.classList.contains('hidden') && e.getBoundingClientRect().height > 0; };
    return { screen: top ? top.name : null, depth: H.stack.length, modal: H.modal ? (H.modal.el.querySelector('h2') || {}).textContent || 'dialog' : null,
      player: !!H.player.active, menu: vis('.player .menu'), upnext: vis('.player .upnext'), end: vis('.player .end-card') };
  };
}

// Wait for the page to show what the last key or call did: its handler has already run, so two animation frames
// (layout and paint) are enough, and the test never bets on a timer (docs/CI.md "The timing lint").
const settle = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))));
async function shot(b, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(SHOTS, `${name}.png`), Buffer.from(data, 'base64'));
}
const where = (b) => b.evaluate(() => window.__where());
// Focus a control by its name and press OK on it (a real Enter), as a person would after walking to it.
async function okOn(b, sel) {
  await b.evaluate((s) => { const H = window.__tvHarness, el = document.querySelector(s); if (!el) throw new Error('no ' + s); H.focus(el); }, sel);
  await b.key('Enter');
  await settle(b);
}
async function home(b) {
  await b.evaluate(() => { const H = window.__tvHarness; if (H.player.active) H.player.close(true); if (H.modal) H.closeModal(); H.openTab('home'); });
  await b.waitFor(() => document.querySelector('.screen.home.active .card') && window.__tvHarness.nav.current, { what: 'Home' });
}
// Walk a screen; then press Back (real Escape) until `out` says we are out, at most `tries` times.
async function sweep(b, report, name, out, tries = 1) {
  await settle(b);
  await shot(b, name);
  const r = await b.evaluate((n) => Object.assign({ name: n }, window.__reach()), name);
  r.where = await where(b);
  r.back = [];
  let ok = false;
  for (let i = 0; i < tries && !ok; i++) {
    await b.key('Escape');
    await settle(b);
    const w = await where(b);
    r.back.push(w);
    ok = await b.evaluate(out, r.where, w);
  }
  r.backOut = ok;
  await b.evaluate(() => { window.__restore = null; });
  report.push(r);
  return r;
}
// Back on a first screen asks "Exit Clearstream?"; Back again closes it, leaving the screen as it was.
const asksExit = (was, now) => now.modal === 'Exit Static?' && now.screen === was.screen;
const popped = (was, now) => !now.modal && now.depth < was.depth;
const closedDialog = (was, now) => !now.modal && now.screen === was.screen;

function summary(report) {
  const lines = [];
  for (const r of report) {
    lines.push(`${r.name}: ${r.reached}/${r.controls} reached in ${r.steps} steps (longest path ${r.longest})${r.backOut ? '' : ' BACK STUCK'}`);
    for (const u of r.unreached) lines.push(`  unreached: ${u}`);
    for (const f of r.badFocus) lines.push(`  focus: ${f}`);
    for (const j of r.jumps) lines.push(`  jump: ${j.dir} ${j.from} -> ${j.to}`);
    for (const l of r.leaves) lines.push(`  leaves: ${l}`);
    for (const p of r.replays) lines.push(`  replay: ${p}`);
  }
  return lines.join('\n');
}
function finish(t, report, label) {
  const text = summary(report);
  t.diagnostic(text);
  if (OUT) fs.writeFileSync(OUT.replace(/(\.json)?$/, `-${label}.json`), JSON.stringify(report, null, 2));
  const holes = report.flatMap((r) => [
    ...r.unreached.map((u) => `${r.name}: can't reach ${u}`),
    ...r.badFocus.map((f) => `${r.name}: ${f}`),
    ...r.jumps.map((j) => `${r.name}: ${j.dir} jumps rows, ${j.from} -> ${j.to}`),
    ...r.replays.map((p) => `${r.name}: walk replay failed, ${p}`),
    ...(r.backOut ? [] : [`${r.name}: Back doesn't get out (${JSON.stringify(r.back)})`]),
  ]);
  assert.deepEqual(holes, [], `D-pad holes:\n${text}`);
}

test('U12-4: TV Home uses the same seconds and minutes as the web', { skip }, async () => {
  const b = await tv([{ ...RESUME[0], duration: 180, position: 94.1 }, { ...RESUME[1], duration: 180, position: 140 }]);
  try {
    await b.waitFor(() => document.querySelectorAll('.screen.home.active .card[aria-label^="Continue "] .sub').length === 2);
    const { labels, inline } = await b.evaluate(() => {
      const [film, series] = document.querySelectorAll('.screen.home.active .card[aria-label^="Continue "] .sub');
      // Chrome inserts a newline in innerText between flex items even when they share a line.
      const [episode, time] = [...series.children].map(el => el.getBoundingClientRect());
      return {
        labels: [film.innerText, series.textContent],
        inline: episode.width > 0 && time.width > 0 && episode.top === time.top && episode.right <= time.left,
      };
    });
    assert.deepEqual(labels, ['2 min left', 'S1 E2 · 40 sec left']);
    assert.ok(inline, 'the remaining time sits beside the episode on the same line');
  } finally {
    try { assert.deepEqual(await b.errors(), []); } finally { await b.close(); }
  }
});

test('R1: Home, its card menu, the grids and Search: every control reachable, visibly focused; Back gets out', { skip, timeout: 240000 }, async (t) => {
  const b = await tv();
  const report = [];
  try {
    await sweep(b, report, 'home', asksExit);
    // Back asked "Exit Clearstream?" (asksExit): walk that dialog, then its Back closes it.
    await sweep(b, report, 'exit-dialog', closedDialog);
    // The Continue card's menu (Info, or OK held).
    await b.evaluate(() => { const H = window.__tvHarness, card = document.querySelector('.screen.home.active .card'); H.focus(card); H.screens.home.cardMenu(card); });
    await sweep(b, report, 'home-card-menu', closedDialog);
    for (const tab of ['films', 'series', 'mylist']) {
      await home(b);
      await b.evaluate((id) => window.__tvHarness.openTab(id), tab);
      await b.waitFor(() => document.querySelector('.screen.grid.active .card.is-focus, .screen.grid.active .card'), { what: `the ${tab} grid` });
      await sweep(b, report, `grid-${tab}`, popped);
    }
    await home(b);
    await b.evaluate(() => window.__tvHarness.openTab('search'));
    await b.waitFor(() => document.querySelector('.screen.search.active .key.is-focus'), { what: 'Search' });
    await sweep(b, report, 'search-empty', popped);
    await home(b);
    await b.evaluate(() => window.__tvHarness.openTab('search'));
    await b.waitFor(() => document.querySelector('.screen.search.active .key.is-focus'), { what: 'Search' });
    for (const c of ['a', 'r']) {
      await b.evaluate((ch) => { const H = window.__tvHarness; const k = [...document.querySelectorAll('.screen.search.active .key')].find((e) => e.textContent.trim().toLowerCase() === ch); H.focus(k); H.activate(k); }, c);
    }
    await b.waitFor(() => document.querySelector('.screen.search.active .card'), { what: 'search results', timeout: 10000 });
    // With a query, Back on the keyboard erases first (two letters), then leaves.
    await sweep(b, report, 'search-typed', popped, 3);
    finish(t, report, 'r1');
  } finally {
    if (b.unanswered.length) t.diagnostic(`unanswered: ${[...new Set(b.unanswered)].join(", ")}`);
    await b.close();
  }
});

test('R2: title pages, Versions, Settings and the people screens: every control reachable, visibly focused; Back gets out', { skip, timeout: 240000 }, async (t) => {
  const b = await tv();
  const report = [];
  try {
    const openLib = async (i, what) => {
      await home(b);
      await b.evaluate((n) => { const H = window.__tvHarness; H.openTitle(H.entryFromLib(H.lib.items[n])); }, i);
      await b.waitFor(() => document.querySelector('.screen.title.active .t-actions .btn.is-focus'), { what, timeout: 10000 });
    };
    await openLib(0, 'the film title page');
    await sweep(b, report, 'title-film', popped);
    await openLib(0, 'the film title page');
    // Arrival has two files, so its page offers Versions once the page has settled.
    await b.waitFor(() => [...document.querySelectorAll('.screen.title.active .btn')].some((e) => /Versions/.test(e.textContent)),
      { what: 'the Versions button', timeout: 10000 });
    await b.evaluate(() => { const H = window.__tvHarness; if (H.modal) H.closeModal(); H.screens.title.versions(); });
    await sweep(b, report, 'title-versions', closedDialog);
    await openLib(FILMS.length + 1, 'the two-season title page');
    await b.waitFor(() => document.querySelector('.screen.title.active .ep-rail .f'), { what: 'the episode rail', timeout: 10000 });
    await sweep(b, report, 'title-series', popped);
    await home(b);
    await b.evaluate(() => window.__tvHarness.openTab('settings'));
    await b.waitFor(() => document.querySelector('.screen.settings.active .f.is-focus'), { what: 'Settings' });
    await sweep(b, report, 'settings', popped);
    await b.evaluate(() => window.__tvHarness.show('signin', {}, { reset: true }));
    await b.waitFor(() => document.querySelector('.screen.signin.active .key.is-focus'), { what: 'sign-in' });
    await sweep(b, report, 'signin', asksExit);
    await b.key('Escape'); await settle(b);
    const people = [{ id: 1, name: 'viewer', current: true }, { id: 2, name: 'sbx-kid' }, { id: 3, name: 'sbx-grown', asks: true, pin: true }];
    await b.evaluate((p) => { const H = window.__tvHarness; if (H.modal) H.closeModal(); H.show('whos', { tiles: { tiles: p, focus: 0 } }, { reset: true }); }, people);
    await b.waitFor(() => document.querySelector('.screen.whos.active .person.is-focus'), { what: "Who's watching?" });
    await sweep(b, report, 'whos', asksExit);
    await b.key('Escape'); await settle(b);
    await b.evaluate((p) => { const H = window.__tvHarness; if (H.modal) H.closeModal(); H.show('whoskey', { tile: p[2] }); }, people);
    await b.waitFor(() => document.querySelector('.screen.whoskey.active .f.is-focus'), { what: 'the grown-up key' });
    await sweep(b, report, 'whoskey', popped);
    await b.evaluate(() => { const H = window.__tvHarness; H.show('whosadd', {}); });
    await b.waitFor(() => document.querySelector('.screen.whosadd.active .f.is-focus'), { what: 'Add a person' });
    await sweep(b, report, 'whosadd', popped);
    finish(t, report, 'r2');
  } finally {
    if (b.unanswered.length) t.diagnostic(`unanswered: ${[...new Set(b.unanswered)].join(", ")}`);
    await b.close();
  }
});

test('R3: the player, its menus, Up next, the end card and a dialog over it: every control reachable; Back gets out', { skip, timeout: 240000 }, async (t) => {
  const b = await tv();
  const report = [];
  try {
    const play = async () => {
      await b.evaluate(() => { const H = window.__tvHarness; if (H.modal) H.closeModal(); if (H.player.active) H.player.close(true); const g = H.lib.byMedia[11]; H.player.open({ media: g.files[0].media, group: g }); });
      await b.waitFor(() => {
        const row = document.querySelector('.player .osd-buttons');
        const H = window.__tvHarness;
        return row && ['Audio', 'Subtitles', 'Quality'].every((n) => !row.querySelector(`[aria-label="${n}"]`).classList.contains('hidden'))
          && !row.querySelector('.osd-btn.next').classList.contains('hidden') && H.player.__s() && H.player.__s().next;
      }, { what: 'the player with Audio, Subtitles, Quality and Next episode' });
      await settle(b);
    };
    await play();
    // The controls stay up while the walk runs (their timer is reset by each press).
    await b.evaluate(() => { const H = window.__tvHarness; H.focus(document.querySelector('.player .scrub')); });
    await sweep(b, report, 'player', (was, now) => !now.player);
    for (const m of ['Audio', 'Subtitles', 'Quality']) {
      await play();
      await okOn(b, `.player .osd-buttons [aria-label="${m}"]`);
      await b.evaluate((label) => {
        const H = window.__tvHarness;
        window.__restore = () => { const el = document.querySelector(`.player .osd-buttons [aria-label="${label}"]`); H.focus(el); H.activate(el); };
      }, m);
      await sweep(b, report, `player-menu-${m.toLowerCase()}`, (was, now) => now.player && !now.menu);
    }
    await play();
    await b.evaluate(() => window.__tvHarness.player.__upnext());
    await sweep(b, report, 'player-upnext', (was, now) => now.player && !now.upnext);
    await play();
    assert.equal(await b.evaluate(() => {
      const p = window.__tvHarness.player;
      p.__s().unattended = 2;
      p.__upnext();
      return document.querySelector('.player .upnext:not(.hidden) .label').textContent;
    }), 'Still watching?');
    await sweep(b, report, 'still-watching', (was, now) => now.player && !now.upnext);
    assert.deepEqual(await b.errors(), []);
    await play();
    await b.evaluate(() => window.__tvHarness.player.__end());
    await sweep(b, report, 'player-end-card', (was, now) => !now.player || !now.end);
    await play();
    await b.evaluate(() => window.__tvHarness.openModal('Playing on too many screens', 'A test dialog over the player.',
      [{ label: 'Play here instead', primary: true, run: () => {} }, { label: 'Not now', run: () => {} }]));
    await sweep(b, report, 'player-dialog', (was, now) => !now.modal);
    finish(t, report, 'r3');
  } finally {
    if (b.unanswered.length) t.diagnostic(`unanswered: ${[...new Set(b.unanswered)].join(", ")}`);
    await b.close();
  }
});
