'use strict';
// Day 32, smart Auto-get on the series sheet (docs/FOLLOW-SHOWS.md "Smart Auto-get") in a real browser (headless Chrome
// at a phone size; tests/sheet_browser.js), the page drawn for real so a ReferenceError or a layout jump shows.
// S1  "Auto-get as I watch" is on the sheet, off, with what it does in words; a press asks the server and the one line
//     it may say appears (a person who agreed before is asked nothing).
// S2  A person who said "Not now" is asked again, in the sheet's own words, only when they switch a show on themselves;
//     Cancel leaves it off and sends nothing; "Turn on" sends the rights yes.
// S3  When the household switch is off, or the answer fails, the row is gone and the sheet shows nothing in its place.
// S5  The administrator's Settings has the household switch and the nightly share (0 to 20); a change posts the whole
//     setting.
// S6  A person never asked is asked once, "Auto-get the shows you watch?", Yes / Not now; Not now sends no rights yes
//     and the question does not come back; Yes sends it.
// S7  A show marked "Not interested" says why it stays off.
// S8  Settings → Auto-get shows has the person's own switch for every show; turning it on asks the rights once.
// S9  Yes, then the answer fails: the person is told (not left with nothing); switching a show off says that a
//     download already started keeps running and is removed in Downloads.
// S10 Settings: the two smart panels arriving late (or being off, or failing) move nothing below them: Library health's
//     rows stay where they were, so a press never lands on the wrong row (d7_server's Clear flaked on this).
// S4  The row arriving later moves nothing the person is reading: the title and Play stay where they were; at 390 px it
//     stays inside the screen.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_smart_sheet_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
// The page asked the server about the show (the answer then draws or removes the row).
const asked = async (b, path = URL, method = 'GET') => { for (let i = 0; i < 100 && !b.requests.some((r) => r.method === method && r.path === path); i += 1) await wait(50); await wait(300); };
const SHOW = { id: 'tt0000050', kind: 'series', title: 'Sandbox Show', year: '2020', description: 'A show about a thing that happens to a person.', poster: null,
  backdrop: null, genres: ['Drama'], cast: [], directors: [], runtime: '25 min',
  episodes: [1, 2, 3, 4].map((n) => ({ season: n > 2 ? 2 : 1, episode: n, title: `Episode ${n}`, released: `2020-01-0${n}`, overview: 'Words.' })) };
const AVAIL = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  summary: { seasons: 2, ready: 0, specials_ready: 0, missing: 4, downloading: 0, upcoming: 0, unknown: 0, total: 4, complete: false } };
const URL = `/api/smart-get/${SHOW.id}`;

async function sheet(smart, { width = 390, extra = {} } = {}) {
  const answers = { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: AVAIL,
    [`/api/follows/${SHOW.id}`]: { following: false }, [URL]: smart, ...extra };
  const b = await launch({ viewport: { width, height: 844 }, mobile: width < 700, answers });
  await b.open(`#/title/series/${SHOW.id}`);
  // Page functions are sent as text, so the helper they share lives in the page.
  await b.evaluate(() => { window.row = () => document.querySelector('#title-dialog .smart-row'); });
  return b;
}

test('S1. the sheet offers "Auto-get as I watch", off, and says the line the server says', { skip }, async () => {
  let on = false;
  const b = await sheet((req) => {
    if (req.method === 'PUT') on = req.body.on;
    return { available: true, account: true, asked: true, on, line: on ? 'Getting the next episode, since you’re watching' : '', note: '' };
  });
  try {
    await b.waitFor(() => window.row()?.querySelector('input[type=checkbox]'), { what: 'the row' });
    const first = await b.evaluate(() => ({ text: window.row().textContent, checked: window.row().querySelector('input').checked, hidden: window.row().hidden }));
    assert.equal(first.checked, false);
    assert.equal(first.hidden, false);
    assert.match(first.text, /Auto-get as I watch/);
    assert.match(first.text, /gets the next episodes, and the next season/i);
    assert.doesNotMatch(first.text, /since you/);
    await b.click('#title-dialog .smart-row input');
    await b.waitFor(() => /since you’re watching/.test(window.row().textContent), { what: 'the line' });
    assert.equal(await b.evaluate(() => document.activeElement === window.row().querySelector('input')), true, 'the keyboard stays on the switch');
    const put = b.requests.find((r) => r.method === 'PUT' && r.path === URL);
    assert.equal(put.body.on, true);
    assert.notEqual(put.body.attest_rights, true, 'a person who agreed before is not asked again');
    assert.equal(await b.evaluate(() => document.querySelector('#title-dialog .smart-line').getAttribute('role')), 'status');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('S2. a first yes asks in words, Cancel sends nothing, Turn on sends the rights yes', { skip }, async () => {
  let on = false;
  const b = await sheet((req) => {
    if (req.method === 'PUT') on = req.body.on;
    return { available: true, account: on, asked: true, on, line: '', note: '' };
  });
  try {
    await b.waitFor(() => window.row()?.querySelector('input[type=checkbox]'), { what: 'the row' });
    await b.click('#title-dialog .smart-row input');
    await b.waitFor(() => /right to download/.test(window.row().textContent), { what: 'the question' });
    assert.equal(await b.evaluate(() => window.row().querySelector('input').checked), false, 'not shown ticked while it asks');
    assert.equal(b.requests.some((r) => r.method === 'PUT' && r.path === URL), false, 'nothing is sent before the yes');
    await b.evaluate(() => [...window.row().querySelectorAll('button')].find((x) => x.textContent === 'Cancel').click());
    await b.waitFor(() => !/right to download/.test(window.row().textContent), { what: 'Cancel' });
    assert.equal(await b.evaluate(() => window.row().querySelector('input').checked), false);
    assert.equal(b.requests.some((r) => r.method === 'PUT' && r.path === URL), false);
    await b.click('#title-dialog .smart-row input');
    await b.waitFor(() => /right to download/.test(window.row().textContent), { what: 'the question again' });
    await b.evaluate(() => [...window.row().querySelectorAll('button')].find((x) => x.textContent === 'Turn on').click());
    await b.waitFor(() => window.row().querySelector('input').checked && !/right to download/.test(window.row().textContent), { what: 'on' });
    const put = b.requests.find((r) => r.method === 'PUT' && r.path === URL);
    assert.deepEqual(put.body, { on: true, attest_rights: true });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('S3. with the household switch off, or no answer, the row is gone', { skip }, async () => {
  for (const smart of [{ available: false, account: false, asked: false, on: false, line: '', note: '' }, reply(500, { detail: 'broke' })]) {
    const b = await sheet(smart);
    try {
      await b.waitFor(() => document.querySelector('#title-dialog[open] .episode-toolbar'), { what: 'the sheet' });
      await asked(b);
      assert.equal(await b.evaluate(() => { const r = window.row(); return !r || r.hidden || r.getBoundingClientRect().height === 0; }), true);
    } finally {
      await b.close();
    }
  }
});

test('S4. the row arriving late moves neither the title nor Play, and fits a phone', { skip }, async () => {
  let release;
  const held = new Promise((r) => { release = r; });
  const b = await sheet(async () => { await held; return { available: true, account: true, asked: true, on: false, line: '', note: '' }; });
  try {
    await b.waitFor(() => document.querySelector('#title-dialog[open] .title-hero-content h1, #title-dialog[open] .title-hero-content h2'), { what: 'the title' });
    await wait(300);
    const where = () => b.evaluate(() => {
      const box = (s) => { const r = document.querySelector(s)?.getBoundingClientRect(); return r && [Math.round(r.top), Math.round(r.height)]; };
      return { hero: box('.title-hero-content'), play: box('#title-dialog .hero-actions'), row: box('#title-dialog .smart-row') };
    });
    const before = await where();
    release();
    await b.waitFor(() => document.querySelector('#title-dialog .smart-row input'), { what: 'the row' });
    await wait(300);
    const after = await where();
    assert.deepEqual(after.hero, before.hero, 'the title block stayed');
    assert.deepEqual(after.play, before.play, 'Play stayed');
    assert.ok(Math.abs(after.row[1] - before.row[1]) < 24, `the row filled the room kept for it (${before.row[1]} -> ${after.row[1]})`);
    const fits = await b.evaluate(() => { const r = document.querySelector('#title-dialog .smart-row').getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; });
    assert.equal(fits, true);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('S5. the administrator\'s switch and nightly share post the whole setting', { skip }, async () => {
  let cfg = { enabled: true, per_night: 6 };
  const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
  const b = await launch({ answers: { '/api/auth/session': ADMIN, '/api/admin/smart-get': (req) => { if (req.method === 'PUT') cfg = { ...req.body }; return cfg; } } });
  try {
    await b.open('#/settings');
    await b.waitFor(() => [...document.querySelectorAll('label.check')].some((l) => l.textContent === 'Smart Auto-get'), { what: 'the switch' });
    await b.waitFor(() => !!document.querySelector('select[aria-label="Downloads a night for each person"]'), { what: 'the nightly share' });
    assert.deepEqual(await b.evaluate(() => [...document.querySelector('select[aria-label="Downloads a night for each person"]').options].map((o) => +o.value)), [0, 1, 2, 3, 6, 10, 20]);
    await b.evaluate(() => { const s = document.querySelector('select[aria-label="Downloads a night for each person"]'); s.value = '10'; s.dispatchEvent(new Event('change')); });
    // the server's answer redraws the panel; wait for it before pressing the switch
    await b.waitFor(() => { const s = document.querySelector('select[aria-label="Downloads a night for each person"]'); return s && s.value === '10'; }, { what: 'the new share' });
    await asked(b, '/api/admin/smart-get', 'PUT');
    assert.deepEqual(b.requests.filter((r) => r.method === 'PUT' && r.path === '/api/admin/smart-get').map((r) => r.body), [{ enabled: true, per_night: 10 }]);
    await b.evaluate(() => [...document.querySelectorAll('label.check')].find((l) => l.textContent === 'Smart Auto-get').querySelector('input').click());
    await b.waitFor(() => document.querySelector('select[aria-label="Downloads a night for each person"]')?.disabled, { what: 'off (the share stays, greyed, so the panel keeps its size)' });
    assert.deepEqual(b.requests.filter((r) => r.method === 'PUT').pop().body, { enabled: false, per_night: 10 });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('S6. a person never asked is asked once; Not now sends no rights yes and does not come back; Yes sends it', { skip }, async () => {
  let me = { account: false, asked: false };
  const b = await sheet((req) => ({ available: true, ...me, on: me.account, line: '', note: '' }), {
    extra: { '/api/smart-get': (req) => { if (req.method === 'PUT') me = { account: req.body.on, asked: true }; return { on: me.account, asked: me.asked, available: true }; } } });
  try {
    await b.waitFor(() => /Auto-get the shows you watch\?/.test(window.row()?.textContent), { what: 'the question' });
    const text = await b.evaluate(() => window.row().textContent);
    assert.match(text, /Gets what comes next, overnight\. Only for shows you have the right to download/);
    assert.equal(await b.evaluate(() => !!window.row().querySelector('input[type=checkbox]')), false, 'the question comes before the switch');
    await b.evaluate(() => [...window.row().querySelectorAll('button')].find((x) => x.textContent === 'Not now').click());
    await b.waitFor(() => window.row().querySelector('input[type=checkbox]'), { what: 'the switch after Not now' });
    const put = b.requests.find((r) => r.method === 'PUT' && r.path === '/api/smart-get');
    assert.deepEqual(put.body, { on: false });
    assert.doesNotMatch(await b.evaluate(() => window.row().textContent), /Auto-get the shows you watch/);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
  me = { account: false, asked: false };
  const c = await sheet((req) => ({ available: true, ...me, on: me.account, line: '', note: '' }), {
    extra: { '/api/smart-get': (req) => { if (req.method === 'PUT') me = { account: req.body.on, asked: true }; return { on: me.account, asked: me.asked, available: true }; } } });
  try {
    await c.waitFor(() => /Auto-get the shows you watch\?/.test(window.row()?.textContent), { what: 'the question' });
    await c.evaluate(() => [...window.row().querySelectorAll('button')].find((x) => x.textContent === 'Yes').click());
    await c.waitFor(() => window.row().querySelector('input[type=checkbox]')?.checked, { what: 'on after Yes' });
    assert.deepEqual(c.requests.find((r) => r.method === 'PUT' && r.path === '/api/smart-get').body, { on: true, attest_rights: true });
    assert.deepEqual(await c.errors(), []);
  } finally {
    await c.close();
  }
});

test('S7. a show marked Not interested says why it stays off', { skip }, async () => {
  const b = await sheet({ available: true, account: true, asked: true, on: false, line: '', note: 'You marked this show Not interested, so it stays off.' });
  try {
    await b.waitFor(() => window.row()?.querySelector('input[type=checkbox]'), { what: 'the row' });
    assert.match(await b.evaluate(() => window.row().textContent), /You marked this show Not interested, so it stays off\./);
    assert.equal(await b.evaluate(() => window.row().querySelector('input').checked), false);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('S8. Settings has the person\'s own switch; turning it on asks the rights once, off sends nothing else', { skip }, async () => {
  let me = { on: false, asked: false, available: true };
  const b = await launch({ answers: { '/api/smart-get': (req) => { if (req.method === 'PUT') me = { on: req.body.on, asked: true, available: true }; return me; } } });
  try {
    await b.open('#/settings');
    await b.waitFor(() => [...document.querySelectorAll('.smart-row label.check')].some((l) => l.textContent === 'Auto-get the shows I watch'), { what: 'the switch' });
    await b.evaluate(() => [...document.querySelectorAll('.smart-row label.check')].find((l) => l.textContent === 'Auto-get the shows I watch').querySelector('input').click());
    await b.waitFor(() => [...document.querySelectorAll('.smart-row button')].some((x) => x.textContent === 'Turn on'), { what: 'the rights question' });
    assert.equal(b.requests.some((r) => r.method === 'PUT' && r.path === '/api/smart-get'), false, 'nothing is sent before the yes');
    await b.evaluate(() => [...document.querySelectorAll('.smart-row button')].find((x) => x.textContent === 'Turn on').click());
    await b.waitFor(() => [...document.querySelectorAll('.smart-row label.check input')].some((i) => i.checked), { what: 'on' });
    await b.evaluate(() => [...document.querySelectorAll('.smart-row label.check')].find((l) => l.textContent === 'Auto-get the shows I watch').querySelector('input').click());
    await b.waitFor(() => [...document.querySelectorAll('.smart-row label.check input')].every((i) => !i.checked), { what: 'off' });
    for (let i = 0; i < 100 && b.requests.filter((r) => r.method === 'PUT' && r.path === '/api/smart-get').length < 2; i += 1) await wait(50);  // the box unticks at the press; the request follows
    assert.deepEqual(b.requests.filter((r) => r.method === 'PUT' && r.path === '/api/smart-get').map((r) => r.body), [{ on: true, attest_rights: true }, { on: false }]);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('S9. a failed answer after Yes says so; switching off says what keeps running', { skip }, async () => {
  let me = { account: false, asked: false };
  const b = await sheet((req) => (me.account ? reply(500, { detail: 'broke' }) : { available: true, ...me, on: false, line: '', note: '' }), {
    extra: { '/api/smart-get': (req) => { if (req.method === 'PUT') me = { account: req.body.on, asked: true }; return { on: me.account, asked: me.asked, available: true }; } } });
  try {
    await b.waitFor(() => /Auto-get the shows you watch\?/.test(window.row()?.textContent), { what: 'the question' });
    await b.evaluate(() => [...window.row().querySelectorAll('button')].find((x) => x.textContent === 'Yes').click());
    await b.waitFor(() => document.querySelector('.toast'), { what: 'a toast for the failed answer' });
    assert.equal(await b.evaluate(() => !!window.row() && !window.row().hidden), true, 'the row is not removed');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
  let on = true;
  const c = await sheet((req) => { if (req.method === 'PUT') on = req.body.on; return { available: true, account: true, asked: true, on, line: '', note: '' }; });
  try {
    await c.waitFor(() => window.row()?.querySelector('input[type=checkbox]')?.checked, { what: 'the row, on' });
    await c.click('#title-dialog .smart-row input');
    await c.waitFor(() => /Downloads already started keep running/.test(document.body.textContent), { what: 'what keeps running' });
    assert.deepEqual(await c.errors(), []);
  } finally {
    await c.close();
  }
});

test('S10. the smart panels in Settings arrive, are off or fail without moving Library health', { skip }, async () => {
  const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
  const states = {
    on: { account: { on: true, asked: true, available: true }, admin: { enabled: true, per_night: 6 } },
    asking: { account: { on: false, asked: false, available: true }, admin: { enabled: true, per_night: 6 } },
    off: { account: { on: false, asked: false, available: false }, admin: { enabled: false, per_night: 6 } },
    failed: { account: reply(500, { detail: 'no' }), admin: reply(500, { detail: 'no' }) },
  };
  for (const width of [1280, 390]) {
    for (const [name, st] of Object.entries(states)) {
      let release;
      const held = new Promise((r) => { release = r; });
      const hold = (body) => async () => { await held; return body; };
      const b = await launch({ viewport: { width, height: 500 }, answers: { '/api/auth/session': ADMIN,
        '/api/health': { counts: { ok: 10, warning: 0, bad: 0, unreadable: 0, unchecked: 0 }, total: 10, checked: 10, version: 1, checking: null, items: [] },
        '/api/smart-get': hold(st.account), '/api/admin/smart-get': hold(st.admin) } });
      try {
        await b.open('#/settings');
        const top = () => b.evaluate(() => { const p = [...document.querySelectorAll('.panel')].find((e) => e.querySelector('h2,h3')?.textContent === 'Library health'); return p ? Math.round(p.getBoundingClientRect().top + scrollY) : null; });
        await b.waitFor(() => [...document.querySelectorAll('.panel')].some((e) => e.querySelector('h2,h3')?.textContent === 'Library health') && !document.querySelector('.panel.sk[data-title="Library caretaker"]'), { what: 'the rest of Settings' });
        await wait(300);
        const before = await top();
        assert.ok(b.requests.some((r) => r.path === '/api/admin/smart-get'), 'the admin panel asked');
        // The panels are on the page from the start, keeping their room, and say they're waiting (aria-busy) until the
        // answer: that is the signal for "drawn" below, so the measure is after both answers, not a guess at them.
        const busy = () => b.evaluate(() => ({
          account: !!document.querySelector('.smart-row[aria-busy="true"]'),
          admin: [...document.querySelectorAll('.panel[aria-busy="true"]')].some((e) => e.querySelector('h2,h3')?.textContent === 'Smart Auto-get'),
        }));
        assert.deepEqual(await busy(), { account: true, admin: true }, `${name} at ${width}px: both smart panels wait for their answer`);
        release();
        await b.waitFor(() => !document.querySelector('.smart-row[aria-busy="true"]') && ![...document.querySelectorAll('.panel[aria-busy="true"]')].some((e) => e.querySelector('h2,h3')?.textContent === 'Smart Auto-get'),
        { what: 'the smart panels drawn' });
        await wait(400);
        const after = await top();
        assert.ok(Math.abs(after - before) <= 2, `${name} at ${width}px: Library health moved from ${before} to ${after}`);
        assert.deepEqual(await b.errors(), []);
      } finally {
        release();
        await b.close();
      }
    }
  }
});
