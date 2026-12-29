// Day 3, title sheet (docs/PLAY-NOW.md "Day 3: per-episode buttons"): the episode list's Get & play buttons are as
// honest as the main action (day 2's getUnavailable), keep the focus in their row when they change, and say so
// politely. Run: node --test tests/d3_sheet.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// 1  a row whose finished lookup found nothing Play would fetch says "Not available right now" with Check again
//    ("Choose a version" for a pack-only episode); unsure answers keep Get & play; opening the sheet looks nothing up;
// 2  a press or Check again that changes a row moves the focus to the row's new button and announces it;
// 3  copies listed but none Play would pick: the hint doesn't say "None of your sources has a copy right now".
// The rows are the real renderEpisodes block of app.js, run in headless Chromium (a real DOM, for focus).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { dumpDom } = require('./dump_dom.cjs');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = source.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return source.slice(at, end);
};

function words() {
  const ctx = vm.createContext({});
  vm.runInContext(`${between('function startCost(', 'async function releaseChoices(')}\n${between('const GET_WAIT', '// A release in a member')}
    Object.assign(this, { getUnavailable, rowOffer: typeof rowOffer === 'function' ? rowOffer : null, rowNews: typeof rowNews === 'function' ? rowNews : null });`, ctx);
  return ctx;
}
const release = (title, extra = {}) => ({ title, torrent_url: `tok-${title}`, availability: { level: 'good' }, confidence: {}, ...extra });
const answer = (choices = [], extra = {}) => ({ complete: true, sources: 1, errors: [], packs: [], ...extra,
  choices: choices.map((r, i) => ({ recommended: i === 0, release: r, alternates: [] })) });

// ---------- 3: the hint when every match is filtered out but the chooser still lists copies

test('3. copies listed that Play won’t pick: a softer, true hint, never "None of your sources has a copy"', () => {
  const { getUnavailable } = words();
  // Buddy (tt0118787, user team day 2): every copy unshared, so Play has nothing; the chooser lists them all.
  const unshared = getUnavailable(answer([release('Buddy.1997', { availability: { level: 'none' } })]));
  assert.notEqual(unshared.hint, 'None of your sources has a copy right now.');
  assert.deepEqual({ ...unshared }, { label: 'Not available right now', hint: 'No copy Get & play would pick right now. Choose a version to see what your sources list.', listed: true });
  // Another year's film (a possible remake) and a copy with no link: the same.
  assert.equal(getUnavailable(answer([release('Buddy.2003', { confidence: { year_differs: true } })])).listed, true);
  assert.equal(getUnavailable(answer([release('Buddy.1997', { torrent_url: null })])).listed, true);
  // Nothing listed at all: still the plain words; a pack only: Choose a version.
  assert.equal(getUnavailable(answer([])).hint, 'None of your sources has a copy right now.');
  assert.equal(getUnavailable(answer([], { packs: [{}] })).choose, true);
});

test('rowOffer and rowNews: what a row offers, and what is announced after the viewer acted on it', () => {
  const { getUnavailable, rowOffer, rowNews } = words();
  assert.ok(rowOffer && rowNews, 'app.js has rowOffer and rowNews');
  const none = getUnavailable(answer([])), pack = getUnavailable(answer([], { packs: [{}] }));
  const listed = getUnavailable(answer([release('x', { availability: { level: 'none' } })]));
  assert.deepEqual([rowOffer(null), rowOffer(none), rowOffer(pack), rowOffer(listed)], ['get', 'none', 'choose', 'choose']);
  assert.equal(rowNews('S1 E2', 'get', none), 'S1 E2 is not available right now. None of your sources has a copy right now.');
  assert.equal(rowNews('S1 E2', 'none', none, { checked: true }), 'S1 E2 is still not available right now. None of your sources has a copy right now.');
  assert.equal(rowNews('S1 E2', 'none', none), null, 'nothing new, nothing asked: silent');
  assert.equal(rowNews('S1 E3', 'get', pack), 'S1 E3: This episode only comes as part of a bigger pack. Choose a version to see it.');
  assert.equal(rowNews('S1 E2', 'none', null, { checked: true, found: true }), 'S1 E2: a copy was found. Get & play is ready.');
  // Check again that couldn't finish (a source failed): Get & play again, and it says why, not "found".
  assert.match(rowNews('S1 E2', 'none', null, { checked: true }), /couldn’t finish checking/);
  assert.equal(rowNews('S1 E2', 'get', null), null, 'a press that left Get & play up: the player said what happened');
});

// ---------- 1 and 2: the real rows in a real DOM

const CHROME = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find((p) => p && fs.existsSync(p));

// The page: app.js's own h, icon, pressing, getUnavailable and friends, and the renderEpisodes block of renderTitle
// as it is, with the sheet's other parts stubbed. Each scenario writes what it saw; the page posts them as its title.
// `before` runs ahead of the rows' block, in its scope: a declaration there stands in for one of the fakes above.
function runRows(scenarios, before = '') {
  const block = between('  let renderEpisodes = () => {};', '  } else if (isSeries && detailsPending) {');
  const script = `
    ${between('const artImages = ', '// Icons come from')}
    ${between('function icon(', '  return svg;\n}')}  return svg;
    }
    const epShort = (s, e) => \`S\${s} E\${e}\`;
    ${between('function stillWorking(', '// Releases this tab started')}
    ${between('function startCost(', 'async function releaseChoices(')}
    ${between('const GET_WAIT', '// A release in a member')}
    ${between('function plural(', '// A season pack')}
    const whenFree = (draw) => draw(); // day 48 (#202): no press in progress here
    const releaseUrl = (title, t) => \`/releases/\${t.season}/\${t.episode}\`;
    const fmtDay = () => 'Jan 1, 2024', fmtWhen = () => '', followState = () => null, episodeSeen = () => null;
    const libraryEpisodes = () => ({ episodes: 0, specials: 0 }), episodeCount = (n) => \`\${n} episodes\`;
    ${between('const unfinishedFor =', 'function downloadFor(')} // day 47: the app's own (avail.unfinished)
    const healthProblem = () => null; // day 16, web 2: no damaged copy here (tests/d16_web2.cjs)
    const primaryTarget = () => ({ season: 1, episode: 1 }), sheetTarget = primaryTarget /* day 32: New episodes' hint */, localFor = () => null, downloadFor = () => null;
    const playTarget = sheetTarget; // #298 round 2: Play's episode (a picked season's first in a show not started)
    const playButton = () => document.createElement('button'), warmOnIntent = () => {}, openCompletionPlan = () => {}, warmCompletion = () => {};
    const $ = (sel) => (sel === '#player-dialog' ? { open: false } : null);
    const log = { lookups: [], plays: [], chooser: [] };
    let rights = false, nextAnswer = null;
    const rightsRemembered = () => rights;
    const responses = new Map();
    async function releaseChoices(title, target, opts) {
      log.lookups.push({ ep: target.episode, refresh: !!opts.refresh, eager: !!opts.eager });
      await new Promise((r) => setTimeout(r, 20));
      if (nextAnswer) responses.set(releaseUrl(title, target), { data: nextAnswer, at: Date.now() });
      return nextAnswer;
    }
    const pressPlay = async (sheet, target) => { log.plays.push(target.episode); };
    const ep = (n) => ({ season: 1, episode: n, title: \`Episode \${n}\`, released: '2024-01-0' + n });
    const title = { kind: 'series', id: 'tt1', title: 'Sandbox Show', episodes: [ep(1), ep(2), ep(3)] };
    const sheet = { avail: { partial: false, local: [], downloads: [], summary: { ready: 0, downloading: 0, missing: 3, total: 3, seasons: 1 },
      episodes: [1, 2, 3].map((n) => ({ season: 1, episode: n, status: 'missing' })) } };
    const state = { sheet };
    const isSeries = true, detailsPending = false;
    const content = document.createElement('div'), main = document.createElement('div');
    content.append(main);
    document.body.append(content);
    const renderPrimary = () => {}, openChooser = (t) => log.chooser.push(t.episode);
    const none = { complete: true, sources: 1, errors: [], choices: [], packs: [] };
    const found = { ...none, choices: [{ recommended: true, release: { title: 'S01E02', torrent_url: 'u', availability: { level: 'good' }, confidence: {} }, alternates: [] }] };
    responses.set('/releases/1/2', { data: none, at: Date.now() });          // E2: looked up, nothing (the sheet's own lookup)
    responses.set('/releases/1/3', { data: { ...none, packs: [{}] }, at: Date.now() }); // E3: only in a season pack
    const tick = (ms = 80) => new Promise((r) => setTimeout(r, ms));
    const row = (n) => main.querySelector(\`[data-ep="1:\${n}"]\`);
    const look = (n) => ({ buttons: [...row(n).querySelectorAll('button')].map((b) => b.getAttribute('aria-label')),
      state: row(n).querySelector('.episode-state')?.textContent ?? null });
    const focused = () => { const a = document.activeElement; return a?.closest?.('[data-ep]') ? \`\${a.closest('[data-ep]').dataset.ep} \${a.dataset.row ?? a.tagName}\` : a?.tagName; };
    const news = () => main.querySelector('.collection-episodes p.visually-hidden[role=status]')?.textContent ?? null;
    (async () => {
      ${before}
      ${block}
      }
      const out = {};
      ${scenarios}
      document.title = 'RESULT' + JSON.stringify(out);
    })().catch((e) => { document.title = 'RESULT' + JSON.stringify({ error: String(e && e.stack || e) }); });`;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-d3-sheet-'));
  const file = path.join(dir, 'rows.html');
  fs.writeFileSync(file, `<!doctype html><html><head><meta charset="utf-8"></head><body><script>${script}</script></body></html>`);
  try {
    const dom = dumpDom(CHROME, `file://${file}`, { budget: 10000 });
    const got = /<title>RESULT(.*?)<\/title>/s.exec(dom);
    assert.ok(got, 'the page ran');
    const out = JSON.parse(got[1].replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&'));
    assert.equal(out.error, undefined, out.error);
    return out;
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
const skip = !CHROME && 'no Chromium';

test('1. rows use the answers the tab has: E2 "Not available right now", E3 "Choose a version", E1 Get & play; nothing looked up', { skip }, () => {
  const out = runRows(`
    out.e1 = look(1); out.e2 = look(2); out.e3 = look(3); out.lookups = log.lookups.length;
    row(3).querySelector('[data-row=choose]').click();
    out.chooser = log.chooser;`);
  // Day 28 (docs/UI.md): no "Not downloaded" line; the Get & play button says it.
  assert.deepEqual(out.e1, { buttons: ['Get and play S1 E1 Episode 1'], state: null }, 'no answer yet: Get & play');
  assert.deepEqual(out.e2, { buttons: ['Check again for S1 E2 Episode 2'], state: 'Not available right now' });
  assert.deepEqual(out.e3, { buttons: ['Choose a version of S1 E3 Episode 3', 'Check again for S1 E3 Episode 3'], state: 'Only in a bigger pack' });
  assert.equal(out.lookups, 0, 'opening the sheet looks up no episode');
  assert.deepEqual(out.chooser, [3], 'Choose a version opens the chooser on that episode');
});

test('1. unsure answers keep Get & play: a lookup still running, or a source that failed', { skip }, () => {
  const out = runRows(`
    responses.set('/releases/1/2', { data: { ...none, complete: false }, at: Date.now() });
    responses.set('/releases/1/3', { data: { ...none, errors: [{ provider: 'x', message: 'timeout' }] }, at: Date.now() });
    renderEpisodes();
    out.e2 = look(2).buttons; out.e3 = look(3).buttons;`);
  assert.deepEqual(out.e2, ['Get and play S1 E2 Episode 2']);
  assert.deepEqual(out.e3, ['Get and play S1 E3 Episode 3']);
});

test('#309: with some of the show here, a missing row whose ▶ is Get & play says so; one that needs a choice keeps its own', { skip }, () => {
  const out = runRows(`
    sheet.avail.summary = { ...sheet.avail.summary, ready: 1, missing: 2 };
    renderEpisodes();
    out.e1 = look(1); out.e2 = look(2); out.e3 = look(3);`);
  assert.deepEqual(out.e1, { buttons: ['Get and play S1 E1 Episode 1'], state: 'Get & play' });
  assert.equal(out.e2.state, 'Not available right now');
  assert.equal(out.e3.state, 'Only in a bigger pack', 'a pack-only row\u2019s button chooses a version: its own word, not Get & play');
});

test('day 47: a copy that never finished says so on its row, and its ▶ still gets it again in one tap', { skip }, () => {
  const out = runRows(`
    responses.delete('/releases/1/2');
    sheet.avail.unfinished = [{ season: 1, episodes: [2] }];
    renderEpisodes();
    out.e1 = look(1); out.e2 = look(2);
    rights = true;
    row(2).querySelector('[data-row=get]').click();
    await tick(200);
    out.plays = log.plays;`);
  assert.deepEqual(out.e2, { buttons: ['Get and play S1 E2 Episode 2'], state: 'Didn’t finish. Get it again.' });
  assert.deepEqual(out.e1, { buttons: ['Get and play S1 E1 Episode 1'], state: null }, 'only the unfinished episode says it');
  assert.deepEqual(out.plays, [2]);
});

test('2. a first press looks before the rights question: nothing found, the row changes, focus and news follow', { skip }, () => {
  const out = runRows(`
    nextAnswer = none;
    const get = row(1).querySelector('[data-row=get]');
    get.focus();
    get.click();
    out.busy = get.getAttribute('aria-busy');
    renderEpisodes(); // an update while the press runs keeps its button
    out.kept = row(1).querySelector('[data-row=get]') === get;
    await tick(200);
    out.e1 = look(1); out.focus = focused(); out.news = news(); out.plays = log.plays; out.lookups = log.lookups;`);
  assert.equal(out.busy, 'true');
  assert.equal(out.kept, true, 'an update during the press leaves its button (and spinner) in place');
  assert.deepEqual(out.lookups, [{ ep: 1, refresh: false, eager: true }], 'one lookup, Play’s own early-look kind');
  assert.deepEqual(out.plays, [], 'no rights question, no Play: there is nothing to fetch');
  assert.deepEqual(out.e1, { buttons: ['Check again for S1 E1 Episode 1'], state: 'Not available right now' });
  assert.equal(out.focus, '1:1 again', 'focus moves to the row’s new button');
  assert.equal(out.news, 'S1 E1 is not available right now. None of your sources has a copy right now.');
});

test('2. once the rights are answered, a press goes straight to Play (it looks and says why itself)', { skip }, () => {
  const out = runRows(`
    rights = true;
    row(1).querySelector('[data-row=get]').click();
    await tick(200);
    out.plays = log.plays; out.lookups = log.lookups.length;`);
  assert.deepEqual(out.plays, [1]);
  assert.equal(out.lookups, 0);
});

test('2. Check again: asks afresh, keeps the focus while it runs, then on the row’s new button, and says what it found', { skip }, () => {
  const out = runRows(`
    nextAnswer = found;
    const again = row(2).querySelector('[data-row=again]');
    again.focus();
    again.click();
    out.during = { busy: again.getAttribute('aria-busy'), focus: focused(), text: again.textContent };
    await tick(200);
    out.e2 = look(2); out.focus = focused(); out.news = news(); out.lookups = [...log.lookups];
    // Check again finding nothing again: the same row, the focus stays on Check again, and "still" is said.
    nextAnswer = none;
    responses.set('/releases/1/3', { data: none, at: Date.now() });
    renderEpisodes();
    row(3).querySelector('[data-row=again]').focus();
    row(3).querySelector('[data-row=again]').click();
    await tick(200);
    out.e3 = look(3); out.focus3 = focused(); out.news3 = news();`);
  assert.deepEqual(out.during, { busy: 'true', focus: '1:2 again', text: 'Checking…' });
  assert.deepEqual(out.lookups, [{ ep: 2, refresh: true, eager: false }], 'refresh: the server searches again too');
  assert.deepEqual(out.e2.buttons, ['Get and play S1 E2 Episode 2']);
  assert.equal(out.focus, '1:2 get', 'a copy found: Get & play takes the focus');
  assert.equal(out.news, 'S1 E2: a copy was found. Get & play is ready.');
  assert.deepEqual(out.e3.buttons, ['Check again for S1 E3 Episode 3']);
  assert.equal(out.focus3, '1:3 again');
  assert.equal(out.news3, 'S1 E3 is still not available right now. None of your sources has a copy right now.');
});

test('2. any redraw keeps the focus on its row’s control (the list is rebuilt on every update)', { skip }, () => {
  const out = runRows(`
    row(3).querySelector('[data-row=choose]').focus();
    renderEpisodes();
    out.focus = focused();
    out.news = news();`);
  assert.equal(out.focus, '1:3 choose');
  assert.equal(out.news, '', 'nothing the viewer did: nothing announced');
});

// ---------- the other places an episode's answer arrives redraw the rows

test('the sheet’s own lookup, the main Check again and the chooser redraw the episode rows', () => {
  const primary = between('const renderPrimary = (', '// A damaged copy says so');
  assert.match(primary, /if \(getUnavailable\(data\)\) lateEpisodes\(\);/, 'the opened sheet’s lookup');
  assert.match(primary, /if \(state\.sheet === sheet\) lateEpisodes\(\);/, 'the main action’s Check again');
  assert.match(between('const loadChoices = async (', 'const openChooser = ('), /keepReleases\(base, data\);\n\s*renderChoices\(data, target, more\);\n\s*if \(target\) lateEpisodes\(\);/);
  // pressing returns its promise, so the row can redraw once its button is back.
  assert.match(between('function pressing(', '// Releases this tab started'), /return Promise\.resolve\(\)/);
});

// Day 26 (user team F7; docs/BRAND.md "Day 26: polish"): a screen reader heard the rows' buttons as "Resume", "Play",
// "Play", with no episode; the Get & play rows already said theirs. The real playButton, for a member (no file names).
test('day 26: an episode row’s Play and Resume name their episode, as Get & play does', { skip }, () => {
  const out = runRows(`
    out.e1 = look(1).buttons; out.e2 = look(2).buttons;`, `
    ${between('const RESUME_FROM = ', '\n')}
    ${between('function isResumable(', '// An episode row')}
    ${between('function playButton(', '// A slow action says so')}
    const localFor = (avail, t) => ({ media: { id: t.episode, title: \`Sandbox.Show.S01E0\${t.episode}.mkv\` }, season: 1,
      episodes: [t.episode], position: t.episode === 1 ? 600 : 0, duration: 1500 });`);
  assert.deepEqual(out.e1, ['Resume S1 E1 Episode 1'], 'before day 26: "Resume"');
  assert.deepEqual(out.e2, ['Play S1 E2 Episode 2'], 'before day 26: "Play"');
});

// Day 29 round 8 (docs/UI.md "Day 29: round 8"): the blind judges, 0/3 against Netflix's title page: "8 episodes" said
// twice, a Season picker for one season, a filter with nothing to filter, and "Get episodes…" read as cut off.
const shown = `
  const sec = main.querySelector('.collection-episodes');
  out.summary = sec.querySelector('.collection-series-summary').textContent;
  out.counts = sec.querySelector('.season-completion').textContent;
  out.hidden = [...sec.querySelectorAll('.episode-toolbar label')].map((l) => l.hidden);
  out.get = sec.querySelector('.section-head button').textContent;`;
test('R8. one season, nothing here: the count once, no Season picker or status filter, "Get episodes" without "…"', { skip }, () => {
  const out = runRows(shown);
  assert.equal(out.summary, '3 episodes · 1 season');
  assert.equal(out.counts, '', 'before: "3 episodes" again under the pickers');
  assert.deepEqual(out.hidden, [true, true], 'before: a Season picker for one season and a filter with nothing to filter');
  assert.equal(out.get, 'Get episodes');
});

test('R8. guard: two seasons with one episode here keep the Season picker, the filter and the season\'s count', { skip }, () => {
  const out = runRows(shown, `
    const title = { kind: 'series', id: 'tt1', title: 'Sandbox Show', episodes: [ep(1), ep(2), { ...ep(1), season: 2 }] };
    sheet.avail.summary = { ready: 1, downloading: 0, missing: 2, total: 3, seasons: 2 };
    sheet.avail.episodes = [{ season: 1, episode: 1, status: 'ready' }, { season: 1, episode: 2, status: 'missing' },
      { season: 2, episode: 1, status: 'missing' }];`);
  assert.deepEqual(out.hidden, [false, false], 'two seasons to pick from, and something here to filter by');
  assert.equal(out.counts, '1 ready · 1 not downloaded', 'the season\'s own count, adding up to its 2 episodes (day 37)');
});

// Day 30 P0 ("24 episodes · 3 seasons", then "8 episodes" again under the Season picker).
test('P0. several seasons, nothing here: the season\'s count is said once, in its picker ("Season 1 · 2 episodes")', { skip }, () => {
  const out = runRows(`${shown}
    out.options = [...main.querySelectorAll('.collection-episodes select[aria-label=Season] option')].map((o) => o.textContent);`, `
    const title = { kind: 'series', id: 'tt1', title: 'Sandbox Show', episodes: [ep(1), ep(2), { ...ep(1), season: 2 }] };
    sheet.avail.summary = { ready: 0, downloading: 0, missing: 3, total: 3, seasons: 2 };
    sheet.avail.episodes = [{ season: 1, episode: 1, status: 'missing' }, { season: 1, episode: 2, status: 'missing' },
      { season: 2, episode: 1, status: 'missing' }];`);
  assert.equal(out.counts, '', 'before: "2 episodes" under the picker, repeating the show\'s line');
  assert.deepEqual(out.options, ['Season 1 · 2 episodes', 'Season 2 · 1 episode'], 'the count is in the picker');
  assert.equal(out.summary, '3 episodes · 2 seasons', 'the show\'s own line, as before');
});

// Cold search follow-up (docs/COLD-SEARCH.md "The picked episode", the lead 12-24): a search card opened the show at
// episode 1 with the show's blurb, and only Play said which episode was meant. The pick comes first on the page, its
// row is marked, and "Show in the list" brings it back after the viewer looked at another season.
const picked = `
    const ep2 = (s, n, extra = {}) => ({ ...ep(n), season: s, title: \`Episode \${s}.\${n}\`, ...extra });
    const title = { kind: 'series', id: 'tt1', title: 'Sandbox Show',
      episodes: [ep2(1, 1), ep2(1, 2), ep2(1, 3), ep2(2, 1), ep2(2, 2, { overview: 'The one they searched for.' })] };
    sheet.avail.summary = { ready: 0, downloading: 0, missing: 5, total: 5, seasons: 2 };
    sheet.avail.episodes = title.episodes.map((e) => ({ season: e.season, episode: e.episode, status: 'missing' }));
    const sheetTarget = (s) => s.at ?? { season: 1, episode: 1 };
    const $ = (sel, root) => (root ? root.querySelector(sel) : sel === '#player-dialog' ? { open: false } : null);`;
const lookPicked = `
    const top = main.firstElementChild;
    const marked = () => [...main.querySelectorAll('.episode.is-picked')].map((li) => \`\${li.dataset.ep} \${li.getAttribute('aria-current')} \${li.querySelector('.episode-picked')?.textContent}\`);
    out.top = top.matches('section.picked-episode') ? [...top.children].map((el) => el.textContent) : top.className;
    out.season = main.querySelector('.collection-episodes select[aria-label=Season]').value;
    out.marked = marked();
    const season = main.querySelector('.collection-episodes select[aria-label=Season]');
    season.value = '1'; season.dispatchEvent(new Event('change'));
    out.away = { marked: marked(), at: sheet.at ?? null, play: sheet.season ?? null };
    sheet.chose = () => { out.chose = (out.chose ?? 0) + 1; }; // the page's renderPrimary: Play redrawn
    top.querySelector('[data-picked=show]')?.click();
    const at = sheetTarget(sheet);
    out.back = { season: season.value, marked: marked(), focus: focused(), play: \`\${sheet.season ?? '-'} \${at.season}:\${at.episode}\`, chose: out.chose ?? 0 };`;

test('picked. a search card\'s episode: its number, name and description first, its row marked; "Show in the list" brings it back', { skip }, () => {
  const out = runRows(lookPicked, `${picked}
    sheet.picked = sheet.at = { key: 'series/tt1', season: 2, episode: 2, name: 'Episode 2.2', picked: true };`);
  assert.deepEqual(out.top, ['From your search', 'S2 E2 · Episode 2.2', 'The one they searched for.', 'Show in the list'],
    'before: the page opened on the show\'s blurb, nothing said which episode was picked');
  assert.equal(out.season, '2', 'the list opens on the picked episode\'s season');
  assert.deepEqual(out.marked, ['2:2 true From your search']);
  assert.deepEqual(out.away, { marked: [], at: null, play: 1 }, 'another season picked by hand: Play follows it, as before');
  // #912 R1 (the desk): back on the pick, Play goes to it again (before: still S1 E1, the season picked by hand).
  assert.deepEqual(out.back, { season: '2', marked: ['2:2 true From your search'], focus: '2:2 get', play: '- 2:2', chose: 1 });
});

test('picked. guard: a sheet not opened from a search card has no pick section and no marked row', { skip }, () => {
  const out = runRows(`out.top = main.firstElementChild.className; out.marked = main.querySelectorAll('.is-picked, .episode-picked').length;`,
    `${picked}\n    sheet.at = { key: 'series/tt1', season: 2, episode: 1 };`);
  assert.notEqual(out.top, 'picked-episode');
  assert.equal(out.marked, 0);
});
