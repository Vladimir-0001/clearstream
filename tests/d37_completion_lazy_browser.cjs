'use strict';
// Day 37 lean, the #550 payback (docs/FRONTEND-PERFORMANCE.md "Day 37: #550 payback"): Get missing episodes' dialog lives
// in app/static/completion.js. app.js asks for it when the dialog's button is drawn (once the page is idle), so a press
// opens it at once. In real Chrome (tests/sheet_browser.js: the whole app, every API answer canned); assertions are on
// the rendered page, never on source text.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_completion_lazy_browser.cjs. Skipped without Chrome or Chromium.
// C1  Home (no such button) never fetches completion.js; the Library's show with missing episodes fetches it once,
//     before any press; the press opens the plan (its row, the rights box, Start 1 download) with no second fetch;
//     Close puts the focus back on the button; a second press opens it again; no console error or page error
// C2  completion.js failing to load (a weak signal): a toast in lazyPage's plain words, no dialog and no page error;
//     with the network back the next press opens the dialog (Chrome keeps a failed import's answer: it asks afresh)
// C3  r2 (the desk's review of #558): two presses while the file is still on its way open ONE dialog, with one history
//     entry and one plan request (r1 stacked two dialogs, two pushes and two plan asks)
// C4  a newer completion.js than this app.js (a tab left open across an update) that throws once its dialog is open:
//     the dialog closes (a modal makes the toast unpressable), a toast says Try again reloads, with Try again; the
//     throw goes to console.error, where every browser suite's "no errors" check sees it (the follow-up to #558 r2)
// C5  a newer completion.js that wants a helper this app.js does not pass: the stale toast, no dialog at all (it threw
//     before drawing), not "Couldn't check missing episodes / … is not a function"
// C6  a completion.js with no default function: the stale toast, not an unhandled rejection
// C7  the file stalls (a dead connection): the button is busy with a spinner, a second press does nothing; past
//     COMPLETION_WAIT_MS lazyPage's plain toast and the button is itself again; the stalled file landing later opens
//     nothing; the next press asks afresh and opens the plan
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const FILE = fs.readFileSync(path.join(process.env.CS_STATIC_DIR || path.join(__dirname, '..', 'app', 'static'), 'completion.js'), 'utf8');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ERRORS = `(() => {
  const err = console.error, push = history.pushState.bind(history);
  window.__warned = [];
  window.__pushes = 0;
  history.pushState = (s, ...rest) => { if (s?.overlay === 'completion') window.__pushes++; return push(s, ...rest); };
  console.warn = (...a) => window.__warned.push(a.map((x) => (x instanceof Error ? x.name : String(x))).join(' '));
  // Into errors() once: sheet_browser records console.error itself once #557 lands; this adds it only when it did not.
  console.error = (...a) => {
    const errors = window.__sbxErrors = window.__sbxErrors || [], before = errors.length;
    err.apply(console, a);
    if (errors.length === before) errors.push('console.error: ' + a.map(String).join(' '));
  };
})();`;
const SHOW = { id: 'tt0000001', title: 'Sandbox Show', poster: null, episodes: [{ season: 1 }] };
const GROUP = { kind: 'series', name: 'Sandbox Show', title: SHOW, year: 2020, metadata_available: true, size: 1e9, file_count: 1,
  summary: { ready: 1, missing: 2, downloading: 0, upcoming: 0, unknown: 0, seasons: 1, complete: false },
  seasons: [{ season: 1, ready: 1, missing: 2, downloading: 0, unknown: 0, complete: false }],
  files: [{ id: 7, season: 1, episodes: [1], name: 'Sandbox.Show.S01E01.mkv' }] };
const LIBRARY = { items: [GROUP], total: 1, page: 1, page_size: 24, errors: [], downloads_available: true,
  stats: { contributors: [], series: 1, movies: 0 } };
const PLAN = { missing: 2, covered: 2, size: 2e9, note: 'From the sources you have.', notes: [], unresolved: [], errors: [],
  downloads: [{ episodes: [{ season: 1, episode: 2 }, { season: 1, episode: 3 }],
    release: { title: 'Sandbox.Show.S01.1080p', kind: 'season', seasons: [1], size_bytes: 2e9, availability: { label: 'Fast' }, provider: 'local_index' } }] };

// `fail`: completion.js's status instead of the file; `hold`: a promise the file waits for; `file`: another completion.js.
async function app({ fail = 0, file = FILE } = {}) {
  const asked = { completion: 0, plan: 0, fail, file, hold: null };
  const b = await launch({ answers: {
    '/api/library': LIBRARY,
    [`/api/library/series/${SHOW.id}/plan`]: () => { asked.plan++; return PLAN; },
    '/static/completion.js': async () => {
      asked.completion++;
      if (asked.hold) await asked.hold;
      return asked.fail ? reply(asked.fail, null) : text(asked.file, 'text/javascript');
    },
  } });
  await b.send('Page.addScriptToEvaluateOnNewDocument', { source: ERRORS });
  return { b, asked };
}
const button = () => [...document.querySelectorAll('.collection-show button')].find((x) => /Get missing episodes/.test(x.textContent));
const press = (b) => b.evaluate(() => [...document.querySelectorAll('.collection-show button')].find((x) => /Get missing episodes/.test(x.textContent)).click());
const planned = () => !!document.querySelector('dialog.completion-dialog[open] .completion-release');
async function until(check, what) { // a deadline of seconds, never a bet on a short wait
  for (const end = Date.now() + 10_000; Date.now() < end; await wait(50)) if (check()) return;
  assert.fail(`timed out: ${what}`);
}

test('C1. Home never fetches completion.js; the Library fetches it once before a press, which opens the plan at once', { skip }, async () => {
  const { b, asked } = await app();
  try {
    await b.open('#/home');
    await wait(1500);
    assert.equal(asked.completion, 0, 'Home fetched the dialog');
    await b.evaluate(() => { location.hash = '#/library'; });
    await b.waitFor(button, { what: 'Get missing episodes on the show' });
    await until(() => asked.completion === 1, 'the warm fetch while the button is on screen');
    await wait(300); // the module evaluates
    await press(b);
    await b.waitFor(planned, { what: 'the plan in the dialog' });
    assert.equal(asked.completion, 1, 'the press fetched the file again');
    const said = await b.evaluate(() => document.querySelector('dialog.completion-dialog[open]').textContent);
    assert.match(said, /Get missing episodes/);
    assert.match(said, /2 of 2 missing episodes found · 1 download/);
    assert.match(said, /Season 1 pack/);
    assert.match(said, /I have the right to download this content\./);
    assert.ok(await b.evaluate(() => [...document.querySelectorAll('dialog.completion-dialog[open] button')].some((x) => x.textContent === 'Start 1 download' && x.disabled)),
      'Start waits for the rights box');
    await b.evaluate(() => [...document.querySelectorAll('dialog.completion-dialog[open] button')].find((x) => x.textContent === 'Close').click());
    await b.waitFor(() => !document.querySelector('dialog.completion-dialog'), { what: 'the dialog gone' });
    assert.match(await b.evaluate(() => document.activeElement?.textContent ?? ''), /Get missing episodes/, 'focus back on the button');
    await b.waitFor(button, { what: 'the Library drawn again after the close' });
    await press(b);
    await b.waitFor(planned, { what: 'the plan again' });
    assert.equal(asked.completion, 1, 'the second press fetched completion.js again');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('C2. completion.js failing to load: a plain toast, no dialog; the next press with the network back opens it', { skip }, async () => {
  const { b, asked } = await app({ fail: 503 });
  try {
    await b.open('#/library');
    await b.waitFor(button, { what: 'Get missing episodes on the show' });
    await until(() => asked.completion === 1, 'the warm fetch (it fails)');
    await press(b);
    await b.waitFor(() => /Check the connection to Clearstream, then try again\./.test(document.querySelector('.toast')?.textContent ?? ''),
      { what: 'the plain toast' });
    assert.equal(await b.evaluate(() => !!document.querySelector('dialog.completion-dialog')), false, 'no dialog');
    assert.doesNotMatch(await b.evaluate(() => document.querySelector('.toast').textContent), /module|import|static/i);
    assert.deepEqual((await b.errors()).filter((e) => !/Failed to fetch dynamically imported module|503/.test(e)), []);
    asked.fail = 0; // the network is back
    await press(b);
    await b.waitFor(planned, { what: 'the plan after the network came back' });
  } finally {
    await b.close();
  }
});

test('C3. two presses while completion.js is on its way open one dialog: one history entry, one plan request', { skip }, async () => {
  const { b, asked } = await app();
  let release;
  asked.hold = new Promise((r) => { release = r; });
  try {
    await b.open('#/library');
    await b.waitFor(button, { what: 'Get missing episodes on the show' });
    // At once, warm fetch or not (r1 had none): both presses land while the file is held back.
    await press(b);
    await press(b);
    await until(() => asked.completion >= 1, 'the fetch, held back');
    release();
    await b.waitFor(planned, { what: 'the plan in the dialog' });
    await wait(1000); // a second dialog, had one been coming, would be drawn by now
    assert.equal(await b.evaluate(() => document.querySelectorAll('dialog.completion-dialog').length), 1, 'dialogs');
    assert.equal(await b.evaluate(() => window.__pushes), 1, 'history entries');
    assert.equal(asked.plan, 1, 'plan requests');
    assert.equal(asked.completion, 1, 'fetches');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

const staleToast = () => /Clearstream was updated while this page was open\./.test(document.querySelector('.toast')?.textContent ?? '');
async function stale(b, what) {
  await b.waitFor(staleToast, { what: 'the stale toast' });
  // Closed at once (no modal left: the page is not inert); its element goes on the dialog's own "close" event, a task later.
  assert.equal(await b.evaluate(() => !!document.querySelector('dialog[open]')), false, 'no dialog left open');
  assert.doesNotMatch(await b.evaluate(() => document.body.textContent), /Couldn’t check missing episodes/);
  // Pressable: no modal left making the page inert; the label is the sentence's own words.
  assert.ok(await b.evaluate(() => [...document.querySelectorAll('.toast button')].some((x) => x.textContent === 'Try again' && !x.closest('[inert]') && !document.querySelector('dialog[open]'))),
    'Try again offered and pressable');
  // The one error this test means to cause, exactly, and drained: a close() that fails on any error (#557) sees none.
  const errors = await b.errors();
  assert.equal(errors.length, 1, `one error, said: ${errors.join(' | ')}`);
  assert.match(errors[0], new RegExp(`^console\\.error: Clearstream: Get missing episodes failed to open ${what}`));
  await b.evaluate(() => { window.__sbxErrors.length = 0; });
  assert.deepEqual(await b.errors(), [], 'drained');
  assert.equal(await b.evaluate(() => document.querySelector('.collection-show button[aria-busy]')), null, 'the button is itself again');
}

test('C4. a newer completion.js that throws with its dialog open: the dialog closes, Try again reloads, console.error', { skip }, async () => {
  const { b } = await app({ file: `export default async function openCompletionPlan(app) {
  const d = app.h('dialog', { class: 'modal completion-dialog' }, 'Checking sources…');
  document.body.append(d); d.addEventListener('close', () => d.remove()); d.showModal();
  await new Promise((r) => requestAnimationFrame(r));
  app.state.aHelperThisTabLacks();
}
` });
  try {
    await b.open('#/library');
    await b.waitFor(button, { what: 'Get missing episodes on the show' });
    await press(b);
    await stale(b, 'TypeError');
  } finally {
    await b.close();
  }
});

test('C5. a newer completion.js that wants a helper this app.js lacks: the stale toast, no dialog drawn', { skip }, async () => {
  const { b, asked } = await app({ file: 'export default async function openCompletionPlan({ h, api, aNewHelper }) { await api("/api/library/series/tt0000001/plan"); }\n' });
  try {
    await b.open('#/library');
    await b.waitFor(button, { what: 'Get missing episodes on the show' });
    await press(b);
    await stale(b, 'TypeError: completion\\.js wants aNewHelper');
    assert.equal(asked.plan, 0, 'it threw before asking for the plan');
  } finally {
    await b.close();
  }
});

test('C6. a completion.js with no default function: the stale toast, not an unhandled rejection', { skip }, async () => {
  const { b } = await app({ file: 'export default 42;\n' });
  try {
    await b.open('#/library');
    await b.waitFor(button, { what: 'Get missing episodes on the show' });
    await press(b);
    await stale(b, 'TypeError');
  } finally {
    await b.close();
  }
});

test('C7. a stalled file: a busy button, one press; then the plain toast, nothing late; the next press opens the plan', { skip }, async () => {
  const { b, asked } = await app();
  let release;
  asked.hold = new Promise((r) => { release = r; });
  try {
    await b.open('#/library');
    await b.waitFor(button, { what: 'Get missing episodes on the show' });
    await until(() => asked.completion === 1, 'the warm fetch, stalled');
    const started = Date.now();
    await press(b);
    await b.waitFor(() => !!document.querySelector('.collection-show button[aria-busy="true"] .btn-spinner'), { what: 'the busy button' });
    await press(b);
    await b.waitFor(() => /Check the connection to Clearstream, then try again\./.test(document.querySelector('.toast')?.textContent ?? ''),
      { what: 'the plain toast after the wait', timeout: 20_000 });
    assert.ok(Date.now() - started >= 9000, 'it waited COMPLETION_WAIT_MS, not less');
    assert.equal(await b.evaluate(() => document.querySelector('.collection-show button[aria-busy]')), null, 'the button is itself again');
    assert.ok(await b.evaluate(() => !!document.querySelector('.collection-show button .icon, .collection-show button svg')), 'its icon is back');
    release(); // the stalled file lands now: nothing opens
    await wait(1500);
    assert.equal(await b.evaluate(() => !!document.querySelector('dialog.completion-dialog')), false, 'no late dialog');
    assert.equal(asked.plan, 0, 'no late plan request');
    await press(b);
    await b.waitFor(planned, { what: 'the plan after the stall' });
    assert.equal(asked.completion, 2, 'the next press asked afresh');
    assert.equal(await b.evaluate(() => document.querySelectorAll('dialog.completion-dialog').length), 1, 'dialogs');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
