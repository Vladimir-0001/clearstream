'use strict';
// "Free up space" (docs/LIBRARY-CARETAKER.md): what a full drive says, and the way out, in the real web app.
//   An administrator gets a button that opens Manage library over what is already open, largest first. Opening it
//   changes nothing: every deletion stays a choice made inside that window. Everybody else reads who can help, gets
//   no button, and the page never asks for the household's library use.
// S1  Play is refused because the drive is full (a free film's 507)      S2  a download the disk guard holds mid-wait
// S3  any other failure of the same press never talks about space
// S4  while the caretaker is off, the line at the top says that setting a title aside frees nothing yet
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/free_up_space_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt1254207';
const HASH = 'a'.repeat(40);
const ASK = 'Ask the person who runs this server to free some space.';
const TITLE = { id: ID, kind: 'movie', title: 'Big Buck Bunny', year: '2008', description: 'A rabbit.', poster: null, backdrop: null,
  rating: '', runtime: '10 min', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false, trailer: null,
  episodes: [], disambiguator: null };
const OFFER = { id: ID, title: TITLE.title, year: '2008', minutes: 10, size: 61878609, licence: 'CC BY 3.0', state: 'available', pct: 0,
  licence_url: 'https://creativecommons.org/licenses/by/3.0/', source_url: 'https://archive.org/details/BigBuckBunny_124' };
const AVAIL = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const HELD = { hash: HASH, name: 'Big.Buck.Bunny.mkv', title: TITLE.title, phase: 'paused', label: 'Paused', progress: 0.3, dlspeed: 0,
  size: 2e9, season: null, seasons: [], episodes: [], stream: null, added_by: null,
  wait: { stage: 'paused', connected: true, peers: 0, age: 40, held: 'disk' } };
const LIBRARY = { held: [], keep_days: 7, enabled: true, titles: [
  { name: 'Small film', size: 1e9, pick: 'small', last: null }, { name: 'Large film', size: 9e9, pick: 'large', last: null }] };
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';
const BUTTON = '#player-dialog[open] .free-space';

// The sheet's Play pressed, up to the first words that match `until`.
async function press({ admin, width, refused = 507, held = false, library = LIBRARY, until }) {
  const b = await launch({ viewport: { width, height: 844 }, mobile: width < 500, storage: { 'clearstream.rights.sbx-member': '1' }, answers: {
    '/api/auth/session': { ...DEFAULTS['/api/auth/session'], admin },
    [`/api/entertainment/title/movie/${ID}`]: TITLE,
    [`/api/entertainment/availability/movie/${ID}`]: held ? { ...AVAIL, downloads: [HELD] } : { ...AVAIL, free: OFFER },
    [`/api/torrents/${HASH}/resume`]: { ok: true },
    [`/api/free/${ID}/fetch`]: () => reply(refused, { detail: 'There isn’t enough room for it here.' }),
    '/api/caretaker/library': library,
  } });
  try {
    await b.open(`#/title/movie/${ID}`);
    await b.waitFor((sel) => document.querySelector(sel) && !document.querySelector(sel).classList.contains('is-pending'),
      { what: 'the Play button' }, PRIMARY);
    await b.click(PRIMARY);
    await b.waitFor((want) => document.querySelector('#player-dialog[open]')?.innerText.includes(want), { what: until }, until);
    return b;
  } catch (ex) {
    await b.close();
    throw ex;
  }
}
const words = (b) => b.evaluate(() => document.querySelector('#player-dialog[open]').innerText);
const caretaker = (b) => b.requests.filter((r) => r.path.startsWith('/api/caretaker')).map((r) => r.method);

for (const [name, how, says] of [
  ['S1. Play refused by a full drive', {}, 'Your library is full.'],
  ['S2. a download held by a full drive', { held: true }, 'The library’s disk is full'],
]) {
  for (const width of [1280, 390]) {
    test(`${name}: an administrator can open Manage library and come back, at ${width}`, { skip }, async () => {
      const b = await press({ ...how, admin: true, width, until: says });
      try {
        await b.waitFor((sel) => document.querySelector(sel)?.checkVisibility(), { what: 'the button' }, BUTTON);
        assert.equal(await b.evaluate((sel) => document.querySelector(sel).textContent, BUTTON), 'Free up space');
        assert.ok(!(await words(b)).includes(ASK), 'the administrator is not sent to somebody else');
        assert.deepEqual(caretaker(b), [], 'nothing is asked before the press');
        assert.ok(await b.evaluate((sel) => {
          const at = document.querySelector(sel).getBoundingClientRect();
          return at.left >= 0 && at.right <= innerWidth && at.bottom <= innerHeight;
        }, BUTTON), 'the button is on the screen');
        await b.click(BUTTON);
        await b.waitFor(() => document.querySelectorAll('.prune[open] main .row').length === 2, { what: 'the library' });
        const seen = await b.evaluate(() => ({
          first: document.querySelector('.prune main .row strong').textContent,
          chosen: document.querySelectorAll('.prune input:checked').length,
          note: document.querySelector('.prune [role=status]').textContent,
        }));
        assert.equal(seen.first, 'Large film', 'largest first');
        assert.equal(seen.chosen, 0, 'nothing is chosen for them');
        assert.match(seen.note, /7 days after you set a title aside/, 'says when the space comes back');
        assert.match(seen.note, /remove a download in Downloads/, 'and what frees it now');
        await b.click('.prune header button');
        await b.waitFor(() => !document.querySelector('.prune'), { what: 'the window closed' });
        assert.ok((await words(b)).includes(says), 'closing it goes back to where they were');
        assert.deepEqual(caretaker(b), ['GET'], 'nothing was set aside or deleted');
        assert.deepEqual(await b.errors(), []);
      } finally {
        await b.close();
      }
    });
  }

  test(`${name}: a member reads who can help and gets no button`, { skip }, async () => {
    const b = await press({ ...how, admin: false, width: 390, until: ASK });
    try {
      const said = await words(b);
      assert.ok(said.includes(says), said);
      assert.equal(await b.evaluate(() => document.querySelectorAll('.free-space').length), 0);
      assert.deepEqual(caretaker(b), []);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

test('S3. another failure of the same press never talks about space', { skip }, async () => {
  const b = await press({ admin: true, width: 390, refused: 429, until: 'Try again' });
  try {
    assert.doesNotMatch(await words(b), /space|full/i);
    assert.equal(await b.evaluate((sel) => !!document.querySelector(sel)?.checkVisibility(), BUTTON), false);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('S4. with the caretaker off, the window says that a set-aside frees nothing yet', { skip }, async () => {
  const b = await press({ admin: true, width: 390, library: { ...LIBRARY, enabled: false }, until: 'Your library is full.' });
  try {
    await b.waitFor((sel) => document.querySelector(sel)?.checkVisibility(), { what: 'the button' }, BUTTON);
    await b.click(BUTTON);
    await b.waitFor(() => document.querySelectorAll('.prune[open] main .row').length === 2, { what: 'the library' });
    const note = await b.evaluate(() => document.querySelector('.prune [role=status]').textContent);
    assert.match(note, /caretaker is off, so setting a title aside frees nothing until you turn it on/);
    assert.match(note, /remove a download in Downloads/, 'and what frees it now');
    assert.doesNotMatch(note, /days after/);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
