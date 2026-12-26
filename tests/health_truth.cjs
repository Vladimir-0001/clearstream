'use strict';
// Settings → Health says only what a check showed (docs/UI.md "Health: only what was checked"). Before: any automatic
// fix for a part in the last day read "Fixed itself at …" on its row, a failed one too; an administrator's press was
// "Fixed by you"; "Everything’s working" stood over parts nobody could check; a failed check left the old answer
// unmarked; a slow, older answer could overwrite a newer one; an answer without `events` drew nothing. Round 2: an
// action says only what was done and whether it ran, next to the part's latest measured state (a connectivity check
// can't show a restart made delivery faster; a clean-up of the system disk can't free a full films drive); the newest
// request owns the answer and its status, whichever way an older one ends; an old answer stays readable (no opacity)
// and offers no fixes; the Test version (counts: false) never turns the headline into "Everything’s working".
// Each case runs at a 390 px phone and a 1280 px desktop: no sideways scroll, no console error. Fixtures only.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/health_truth.cjs (browser gates: the desk's desktop only).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const T = { skip, timeout: 90e3 }; // bounded: a stuck case fails, it never holds the desk's browser slot
const SIZES = { phone: { viewport: { width: 390, height: 844 }, mobile: true }, desktop: { viewport: { width: 1280, height: 800 } } };
const now = Date.now() / 1000;
const ADMIN = { ...DEFAULTS['/api/auth/session'], username: 'admin', admin: true, csrf_token: 'csrf-admin' };
const SETTINGS = {
  '/api/auth/session': ADMIN,
  '/api/smart-get': { available: true, on: false, account: false, asked: false },
  '/api/admin/smart-get': { enabled: true, per_night: 3 },
  '/api/auth/devices': [],
  '/api/connectors': { items: [] },
  '/api/admin/caretaker': { enabled: false, recent: [] },
};
const OUTSIDE = { id: 'outside', name: 'Outside access', what: 'Lets you watch away from home', counts: true, fix: 'restart-outside-access' };
const ok = { ...OUTSIDE, state: 'ok', since: now - 3600, words: 'Working' };
const broken = { ...OUTSIDE, state: 'broken', since: now - 3600, words: 'Can’t be reached from outside.' };
const unknown = { ...OUTSIDE, state: 'unknown', since: null, words: 'Couldn’t check just now. Check again in a minute.' };
const STORAGE = { id: 'storage', name: 'Storage', what: 'Room for films and the system', counts: true, fix: null };
const BETA = { id: 'beta', name: 'Test version', what: 'Where new versions are tried first', counts: false, fix: null, since: null };
const tried = (ago, extra = {}) => ({ at: now - ago, automatic: true, ok: true, part: 'outside', words: 'restarted outside access',
  why: 'outside access was down for 5 minutes', ...extra });
const page = (parts, events, extra = {}) => {
  const worst = parts.find((p) => p.state === 'broken') ? 'broken' : 'ok';
  return { overall: worst, headline: worst === 'ok' ? 'Everything’s working' : 'Something’s broken',
    detail: worst === 'ok' ? '' : `Outside access: ${broken.words}`, helper: true, watching: 0, parts, events, checked_at: now, ...extra };
};

async function open(size, answer, more = {}) {
  const b = await launch({ ...SIZES[size], answers: { ...SETTINGS, '/api/admin/health': answer, ...more } });
  try {
    await b.open('#/settings');
    await b.waitFor(() => document.querySelector('.hp-part'), { what: 'the Health rows' });
    return b;
  } catch (ex) { await b.close(); throw ex; } // a panel that never draws still lets its Chrome go
}
const read = (b) => b.evaluate(() => {
  const card = document.querySelector('.hp-head').closest('section, .panel, .card') || document.body;
  const row = document.querySelector('.hp-part');
  return {
    head: document.querySelector('.hp-head').innerText, row: row.innerText, card: card.innerText,
    history: document.querySelector('.hp-fixes')?.textContent || '',
    stale: !!document.querySelector('.hp-stale'),
    pageFits: document.documentElement.scrollWidth <= window.innerWidth,
    rowFits: row.scrollWidth <= row.clientWidth + 1,
  };
});
async function check(b, size, fn) {
  const got = await read(b);
  fn(got);
  assert.ok(got.pageFits && got.rowFits, `${size}: no sideways scroll`);
  assert.deepEqual(await b.errors(), [], `${size}: no console error`);
}

for (const size of Object.keys(SIZES)) {
  test(`${size}: a failed automatic fix on a broken part says it failed, never "Fixed itself"`, T, async () => {
    const b = await open(size, page([broken], [tried(600, { ok: false, why: 'timed out' })]));
    try {
      await check(b, size, (g) => {
        assert.match(g.row, /By itself, restarted outside access at .+\. It failed \(timed out\)\./);
        assert.doesNotMatch(g.card, /Fixed itself|It worked/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: a working part keeps quiet about a failed try; the history says it failed`, T, async () => {
    const b = await open(size, page([ok], [tried(600, { ok: false, why: 'timed out' })]));
    try {
      await check(b, size, (g) => {
        assert.doesNotMatch(g.row, /restarted|Fixed/, 'a healthy row is quiet');
        assert.match(g.history, /What was tried \(1\)/);
        assert.match(g.history, /It failed \(timed out\)\./);
        assert.doesNotMatch(g.card, /Fixed itself/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: a fix that ran while the part is still broken says it ran, beside the broken state`, T, async () => {
    const b = await open(size, page([broken], [tried(600)]));
    try {
      await check(b, size, (g) => {
        assert.match(g.row, /Can’t be reached from outside\./);
        assert.match(g.row, /By itself, restarted outside access at .+\. It ran\./);
        assert.doesNotMatch(g.card, /Fixed itself|It worked|Not fixed/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: a restart for slow delivery, then a working connectivity check, never claims it got faster`, T, async () => {
    const slow = tried(600, { why: 'it was slow for 5 min (over 2 s to the first MB)' }); // the 12-21 21:09Z shape
    const b = await open(size, page([{ ...ok, since: now - 590 }], [slow]));
    try {
      await check(b, size, (g) => {
        assert.match(g.row, /Working/);
        assert.match(g.row, /By itself, restarted outside access at .+\. It ran\./);
        assert.match(g.history, /\(it was slow for 5 min \(over 2 s to the first MB\)\)\. It ran\./);
        assert.doesNotMatch(g.card, /It worked|faster|Fixed/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: a system-disk clean-up that ran, with a films drive still full, never says it failed`, T, async () => {
    const full = { ...STORAGE, state: 'broken', since: now - 3600, words: 'The films drive is full: 2 GB free of 4 TB.' };
    const cleaned = tried(600, { part: 'storage', words: 'cleaned up old test files and images', why: 'the system disk was under 15 GB free' });
    const b = await open(size, page([full], [cleaned]));
    try {
      await check(b, size, (g) => {
        assert.match(g.row, /The films drive is full/);
        assert.match(g.row, /By itself, cleaned up old test files and images at .+\. It ran\./);
        assert.doesNotMatch(g.card, /Not fixed|didn’t work|It failed|It worked/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: a check soon after a fix says only that it ran`, T, async () => {
    const b = await open(size, page([ok], [tried(30)]));
    try {
      await check(b, size, (g) => {
        assert.match(g.row, /By itself, restarted outside access at .+\. It ran\./);
        assert.doesNotMatch(g.card, /It worked|Fixed itself|Checking it stays working/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: a press from Settings is never "Fixed by you"; a failed one says it failed`, T, async () => {
    const b = await open(size, page([broken], [tried(300, { automatic: false, ok: false, why: 'not set up here' })]));
    try {
      await check(b, size, (g) => {
        assert.match(g.row, /From Settings, restarted outside access at .+\. It failed \(not set up here\)\./);
        assert.doesNotMatch(g.card, /Fixed by you|Fixed itself/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: a part nobody could check: no "Everything’s working", no claim the fix worked`, T, async () => {
    const b = await open(size, page([unknown, { ...ok, id: 'app', name: 'Static', fix: null }], [tried(600)]));
    try {
      await check(b, size, (g) => {
        assert.match(g.head, /No problems found in the main version/);
        assert.match(g.head, /1 of 2 parts couldn’t be checked\./);
        assert.doesNotMatch(g.head, /Everything’s working/);
        assert.match(g.row, /By itself, restarted outside access at .+\. It ran\./);
        assert.doesNotMatch(g.card, /It worked|Fixed itself/);
      });
    } finally { await b.close(); }
  });

  test(`${size}: the Test version (not counted) stays apart: never "Everything’s working", unknown or down alike`, T, async () => {
    const app = { ...ok, id: 'app', name: 'Static', fix: null };
    const answers = {
      ...SETTINGS,
      '/api/admin/health': page([ok, app, { ...BETA, state: 'unknown', words: 'Couldn’t check just now. Check again in a minute.' }], []),
      '/api/admin/health?fresh=true': page([ok, app, { ...BETA, state: 'look', words: 'Down. The main version isn’t affected.' }], [],
        { checked_at: now + 1 }),
    };
    const b = await launch({ ...SIZES[size], answers });
    try {
      await b.open('#/settings');
      await b.waitFor(() => document.querySelector('.hp-part'), { what: 'the Health rows' });
      await check(b, size, (g) => {
        assert.match(g.head, /No problems found in the main version/);
        assert.match(g.head, /Test version: Couldn’t check just now/);
        assert.doesNotMatch(g.head, /Everything’s working|parts couldn’t be checked/, 'the Test version isn’t one of the main parts');
      });
      await b.click('.hp-foot button');
      await b.waitFor(() => /Down\./.test(document.querySelector('.hp-head')?.innerText || ''), { what: 'the fresh answer' });
      await check(b, size, (g) => {
        assert.match(g.head, /No problems found in the main version/);
        assert.match(g.head, /Test version: Down\. The main version isn’t affected\./);
        assert.doesNotMatch(g.head, /Everything’s working|parts couldn’t be checked/);
        assert.match(g.card, /Test version\s+Where new versions are tried first\s+Down\./, 'its row stays visible');
      });
    } finally { await b.close(); }
  });

  test(`${size}: an answer without events still draws its rows`, T, async () => {
    const { events, ...bare } = page([ok], []);
    const b = await open(size, bare);
    try {
      await check(b, size, (g) => assert.match(g.row, /Outside access/));
    } finally { await b.close(); }
  });

  test(`${size}: a failed Check again marks the old answer as old, keeps it readable and offers no fix on it`, T, async () => {
    let fail = false;
    const b = await open(size, () => (fail ? reply(500, { detail: 'The helper didn’t answer.' }) : page([ok], [])));
    try {
      await check(b, size, (g) => assert.ok(!g.stale));
      fail = true;
      await b.click('.hp-foot button');
      await b.waitFor(() => document.querySelector('.hp-stale') && !document.querySelector('.hp-foot button').disabled,
        { what: 'the old answer marked, Check again back' });
      const got = await b.evaluate(() => {
        const box = document.querySelector('.hp-stale'), faded = [];
        for (const el of box.querySelectorAll('*')) {
          let o = 1;
          for (let x = el; x && x !== box.parentElement; x = x.parentElement) o *= +getComputedStyle(x).opacity;
          if (o < 1 && el.textContent.trim()) faded.push(`${el.tagName}.${el.className} ${o}`);
        }
        return { faded, fixes: [...box.querySelectorAll('.hp-part .btn')].filter((x) => x.offsetParent).length,
          foot: document.querySelector('.hp-foot').innerText, again: !document.querySelector('.hp-foot button').disabled };
      });
      assert.deepEqual(got.faded, [], 'old text keeps its contrast: nothing faded');
      assert.equal(got.fixes, 0, 'no Restart or Fix it on an old answer');
      assert.ok(got.again, 'Check again stays');
      assert.match(got.foot, /Couldn’t check just now\. Last checked /);
      await check(b, size, (g) => assert.match(g.head, /Everything’s working/, 'the last answer stays, marked old'));
    } finally { await b.close(); }
  });

  test(`${size}: a late failure of the first ask never marks a newer good answer as failed`, T, async () => {
    let release;
    const held = new Promise((r) => { release = r; });
    let plain = 0;
    const answers = {
      ...SETTINGS,
      '/api/admin/health': async () => {
        plain += 1;
        if (plain === 1) { await held; return reply(500, { detail: 'The helper didn’t answer.' }); } // the first, slow, then failed
        return page([ok], []);
      },
      '/api/admin/health?fresh=true': page([{ ...ok, words: 'Working (checked afresh)' }], [], { checked_at: now + 1 }),
    };
    const b = await launch({ ...SIZES[size], answers });
    try {
      await b.open('#/settings');
      await b.waitFor(() => document.querySelector('.hp-foot button'), { what: 'Check again' });
      await b.click('.hp-foot button');
      await b.waitFor(() => /checked afresh/.test(document.querySelector('.hp-part')?.innerText || ''), { what: 'the fresh answer' });
      release();
      await b.waitFor(() => performance.getEntriesByType('resource')
        .some((e) => /\/api\/admin\/health$/.test(e.name) && e.responseEnd > 0), { what: 'the slow failure arrived' });
      await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      const foot = await b.evaluate(() => document.querySelector('.hp-foot').innerText);
      assert.match(foot, /Checked /);
      assert.doesNotMatch(foot, /Couldn’t check/);
      await check(b, size, (g) => {
        assert.ok(!g.stale, 'the newer answer isn’t marked old');
        assert.match(g.row, /checked afresh/);
      });
    } finally { release(); await b.close(); }
  });

  test(`${size}: a late success of an older poll never clears a newer failed check`, T, async () => {
    let release, arrived;
    const held = new Promise((r) => { release = r; });
    const polled = new Promise((r) => { arrived = r; });
    let plain = 0, fail = false;
    const answers = {
      ...SETTINGS,
      '/api/admin/health': async () => {
        plain += 1;
        if (plain === 1) return page([ok], []);
        if (plain === 2) { arrived(); await held; return page([{ ...ok, words: 'Working (old poll)' }], [], { checked_at: now + 2 }); }
        return reply(500, { detail: 'The helper didn’t answer.' }); // later polls: still failing
      },
      '/api/admin/health?fresh=true': () => (fail ? reply(500, { detail: 'The helper didn’t answer.' })
        : page([{ ...ok, words: 'Working (checked afresh)' }], [], { checked_at: now + 1 })),
    };
    const b = await open(size, answers['/api/admin/health'], { '/api/admin/health?fresh=true': answers['/api/admin/health?fresh=true'] });
    try {
      // The page's 30 s poll, shortened in this page only, so the next poll comes a couple of seconds after Check again.
      await b.evaluate(() => { window.setTimeout = ((st) => (f, ms, ...a) => st(f, f.name === 'load' && ms >= 3e4 ? 2e3 : ms, ...a))(window.setTimeout); });
      await b.click('.hp-foot button');
      await b.waitFor(() => /checked afresh/.test(document.querySelector('.hp-part')?.innerText || ''), { what: 'the fresh answer' });
      await polled; // the next poll is asked and held
      fail = true;
      await b.click('.hp-foot button');
      await b.waitFor(() => document.querySelector('.hp-stale'), { what: 'the failed check marked' });
      const done = await b.evaluate(() => performance.getEntriesByType('resource')
        .filter((e) => /\/api\/admin\/health$/.test(e.name) && e.responseEnd > 0).length);
      release();
      await b.waitFor((n) => performance.getEntriesByType('resource')
        .filter((e) => /\/api\/admin\/health$/.test(e.name) && e.responseEnd > 0).length > n, { what: 'the old poll arrived' }, done);
      await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      const foot = await b.evaluate(() => document.querySelector('.hp-foot').innerText);
      assert.match(foot, /Couldn’t check just now\. Last checked /);
      await check(b, size, (g) => {
        assert.ok(g.stale, 'still marked old');
        assert.doesNotMatch(g.row, /old poll/, 'the older answer isn’t drawn');
      });
    } finally { release(); await b.close(); }
  });

  test(`${size}: a slow, older answer never replaces a newer one`, T, async () => {
    let release;
    const held = new Promise((r) => { release = r; });
    let plain = 0;
    const answers = {
      ...SETTINGS,
      '/api/admin/health': async () => {
        plain += 1;
        if (plain === 1) { await held; return page([broken], [], { checked_at: now - 5 }); } // the first, slow
        return page([ok], [], { checked_at: now });
      },
      '/api/admin/health?fresh=true': page([{ ...ok, words: 'Working (checked afresh)' }], [], { checked_at: now + 1 }),
    };
    const b = await launch({ ...SIZES[size], answers });
    try {
      await b.open('#/settings');
      await b.waitFor(() => document.querySelector('.hp-foot button'), { what: 'Check again' });
      await b.click('.hp-foot button');
      await b.waitFor(() => /checked afresh/.test(document.querySelector('.hp-part')?.innerText || ''), { what: 'the fresh answer' });
      release();
      // The slow answer has arrived (its fetch finished), then two frames for the page to handle it: no clock bet.
      await b.waitFor(() => performance.getEntriesByType('resource')
        .some((e) => /\/api\/admin\/health$/.test(e.name) && e.responseEnd > 0), { what: 'the slow answer arrived' });
      await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      await check(b, size, (g) => {
        assert.match(g.row, /checked afresh/, 'the newer answer stays');
        assert.doesNotMatch(g.card, /Something’s broken/);
      });
    } finally { release(); await b.close(); }
  });
}
