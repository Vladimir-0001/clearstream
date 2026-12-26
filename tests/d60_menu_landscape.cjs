// #60 (bugfinder: "the account menu runs off the bottom in landscape"; docs/WEB-UX.md "#60"). A phone on its side (818x~400)
// is wider than the phone layout (767px), so the menu got the desktop rule: fixed under the app bar, no height limit. An
// admin's menu (Sources and Accounts too) is taller than the screen, and Sign out sat below it, out of reach. The real
// web app in headless Chrome (tests/sheet_browser.js): at 818x400 and 844x390 with touch, the open menu ends inside the
// screen and scrolls inside, and Sign out scrolled to is on screen and the element a tap there would hit. On a desktop
// screen nothing changes: no scroll, no cut. On the base (344b1a51) both landscape cases fail (the menu's bottom is past
// the screen's). Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d60_menu_landscape.cjs. Skipped without Chrome or Chromium.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
// An admin: every item of the menu shows (the tallest menu).
const answers = { '/api/auth/session': { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true } };

async function openMenu(viewport, mobile) {
  const b = await launch({ viewport, mobile, answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn')?.getClientRects().length && !document.querySelector('#menu-accounts')?.hidden,
      { what: 'the account button, as an admin' });
    await b.evaluate(() => document.querySelector('.avatar-btn').click());
    await b.waitFor(() => document.querySelector('#account-menu').matches(':popover-open'), { what: 'the menu' });
    // The pop-in animation: a frame for it to start, then every animation in the menu finished (no fixed wait).
    await b.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))
      .then(() => Promise.all(document.querySelector('#account-menu').getAnimations({ subtree: true }).map((a) => a.finished))));
    return b;
  } catch (e) {
    await b.close(); // a browser left open keeps node --test waiting
    throw e;
  }
}
// The menu against the screen, then Sign out scrolled into the menu's view: where it is and what a tap there hits.
const measure = () => {
  const menu = document.querySelector('#account-menu'), out = document.querySelector('#logout-btn');
  const box = menu.getBoundingClientRect();
  const before = { top: box.top, bottom: box.bottom, screen: innerHeight, scrolls: menu.scrollHeight > menu.clientHeight };
  menu.scrollTop = menu.scrollHeight;
  const r = out.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const hit = y >= 0 && y < innerHeight ? document.elementFromPoint(x, y) : null;
  return { ...before, signOut: { top: r.top, bottom: r.bottom, hit: !!hit && out.contains(hit) } };
};

for (const [name, viewport] of [['818x400', { width: 818, height: 400 }], ['844x390', { width: 844, height: 390 }]]) {
  test(`a phone in landscape (${name}): the account menu ends on the screen and Sign out can be reached`, { skip, timeout: 60000 }, async () => {
    const b = await openMenu(viewport, true);
    try {
      const got = await b.evaluate(measure);
      assert.ok(got.bottom <= got.screen, `the menu ends inside the screen: ${JSON.stringify(got)}`);
      assert.ok(got.top >= 0, `the menu starts on the screen: ${JSON.stringify(got)}`);
      assert.ok(got.scrolls, `the menu scrolls inside (an admin's menu is taller than ${name}): ${JSON.stringify(got)}`);
      assert.ok(got.signOut.top >= 0 && got.signOut.bottom <= got.screen, `Sign out is on the screen: ${JSON.stringify(got.signOut)}`);
      assert.ok(got.signOut.hit, `a tap on Sign out hits Sign out: ${JSON.stringify(got.signOut)}`);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

test('a desktop screen (1280x800): the account menu is whole, as before (no scroll)', { skip, timeout: 60000 }, async () => {
  const b = await openMenu({ width: 1280, height: 800 }, false);
  try {
    const got = await b.evaluate(measure);
    assert.equal(got.scrolls, false, `the whole menu shows: ${JSON.stringify(got)}`);
    assert.ok(got.bottom <= got.screen && got.signOut.hit, `Sign out is on the screen: ${JSON.stringify(got)}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
