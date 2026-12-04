'use strict';
// Day 30 P0 (docs/UI.md "Day 30 P0: choose your picture"). The owner: "LET ME CHANGE MY ICON IM THE GREEN GUY". The
// picture was made from the name only (round 6), so nobody could change theirs. The server side (own picture only, 403
// for another's, it lasts) is tests/test_d30_avatar.py.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_p0_avatar.cjs
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ME = { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false };
// What the top bar's and the account menu's pictures show: the face drawn and the colour.
const shown = () => [...document.querySelectorAll('.avatar-btn .av, #menu-avatar .av')].map((av) =>
  `${av.querySelector('use').getAttribute('href')} ${av.style.getPropertyValue('--hue')}`);
// Open the account menu and tap the picture, as a person does: after the page's first frames (route() puts the focus
// on #main in one, which a click before it would lose its focus to).
const openPicker = async () => {
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  document.querySelector('#account-menu').showPopover();
  document.querySelector('#menu-avatar').click();
  // Round 11: the picker is settings.js's, imported on that press; it's drawn (and focused) once that file is in.
  while (!document.querySelector('#avatar-pick').contains(document.activeElement)) await new Promise((r) => requestAnimationFrame(r));
};

test('P0. never picked: the picture from the name, exactly as before', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ME } });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    // Round 6's rule: face name.length % 4 ('sbx-member': 10 % 4 = 2), the hue from the name's letters.
    let hue = 0;
    for (const ch of 'sbx-member') hue = (hue * 31 + ch.charCodeAt(0)) % 360;
    assert.deepEqual(await b.evaluate(shown), [`#i-face2 ${hue}`, `#i-face2 ${hue}`]);
  } finally {
    await b.close();
  }
});

test('P0. tap your picture, pick the green face 2: saved at once, shown everywhere, and after a reload', { skip }, async () => {
  let saved = null;
  const answers = {
    '/api/auth/session': () => ({ ...ME, avatar: saved }),
    '/api/auth/avatar': (req) => { saved = req.body.avatar; return { ...ME, avatar: saved }; },
  };
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    await b.evaluate(openPicker);
    const grid = await b.evaluate(() => {
      const buttons = [...document.querySelectorAll('#avatar-pick button')];
      return { open: !document.querySelector('#avatar-pick').hidden, count: buttons.length,
        labels: buttons.map((x) => x.getAttribute('aria-label')), focused: buttons.includes(document.activeElement) || `${document.activeElement.tagName}#${document.activeElement.id}`,
        named: document.querySelector('#menu-avatar').getAttribute('aria-label') };
    });
    assert.equal(grid.named, 'Choose your picture', 'before: the picture was a span, aria-hidden, that did nothing');
    assert.equal(grid.open, true);
    assert.ok(grid.count >= 24, `every face in every colour (${grid.count})`);
    // Round 12 (UX pass 2 area 17): a colour and an expression ("Green face 2" said nothing of the face).
    assert.ok(grid.labels.includes('Green, laughing') && grid.labels.includes('Red, smiling'), 'each choice says what it is');
    assert.equal(new Set(grid.labels).size, grid.count, 'no two the same');
    assert.equal(grid.focused, true, 'the keyboard and the remote land in the grid');
    await b.evaluate(() => [...document.querySelectorAll('#avatar-pick button')].find((x) => x.getAttribute('aria-label') === 'Green, laughing').click());
    await b.waitFor(() => document.querySelector('.avatar-btn .av')?.style.getPropertyValue('--hue') === '130', { what: 'the new picture' });
    assert.equal(saved, '1:130', 'saved on the NAS at once ("face:hue")');
    assert.deepEqual(await b.evaluate(shown), ['#i-face1 130', '#i-face1 130'], 'the top bar and the account menu');
    // Round 11 area 14: a radio group, so the pick is aria-checked (it was aria-pressed).
    assert.equal(await b.evaluate(() => document.querySelector('#avatar-pick [aria-checked="true"]')?.getAttribute('aria-label')), 'Green, laughing');
    // A reload: the NAS's answer, not this page's memory (nor this device's: its storage is cleared first).
    await b.evaluate(() => { localStorage.clear(); window.oldPage = true; });
    await b.send('Page.reload', {});
    await b.waitFor(() => !window.oldPage && !!document.querySelector('.avatar-btn .av'), { what: 'the picture after a reload' });
    assert.deepEqual(await b.evaluate(shown), ['#i-face1 130', '#i-face1 130']);
  } finally {
    await b.close();
  }
});

test('P0 review. the arrows move within the grid; a broken stored picture falls back; only Switch account names keep one', { skip }, async () => {
  const storage = { 'clearstream.accounts': JSON.stringify(['sbx-member', 'ana', 'ben', 'cy', 'dee', 'eli', 'old1', 'old2']),
    'clearstream.avatars': JSON.stringify({ ana: 7, ben: '9:999', old2: '2:50' }) };
  const b = await launch({ answers: { '/api/auth/session': { ...ME, avatar: '0:0' } }, storage });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    // A stored picture that isn't one (a number, an unknown face) is the picture from the name, not a broken menu.
    const switchers = await b.evaluate(() => [...document.querySelectorAll('#menu-switch .menu-item:not(:last-child) .av use')].map((u) => u.getAttribute('href'))); // not Someone else (round 10 area 8)
    assert.equal(switchers.length, 5, 'Switch account: the other 5 of 6 names');
    assert.ok(switchers.every((href) => /^#i-face[0-3]$/.test(href)), switchers.join(' '));
    const kept = Object.keys(await b.evaluate(() => JSON.parse(localStorage['clearstream.avatars'])));
    assert.ok(!kept.includes('old2'), 'a name Switch account dropped takes its picture with it');
    assert.ok(kept.every((n) => ['sbx-member', 'ana', 'ben', 'cy', 'dee', 'eli'].includes(n)), kept.join(' '));
    await b.evaluate(openPicker);
    const label = () => document.activeElement.getAttribute('aria-label');
    assert.equal(await b.evaluate(label), 'Red, smiling', 'the current picture has the focus');
    await b.key('ArrowRight');
    assert.equal(await b.evaluate(label), 'Red, laughing');
    await b.key('ArrowDown');
    assert.equal(await b.evaluate(label), 'Yellow, laughing', 'down a row (two colours of 4 faces a row): the same face');
    await b.key('ArrowLeft');
    await b.key('ArrowUp');
    await b.key('ArrowUp');
    assert.equal(await b.evaluate(label), 'Choose your picture', 'up off the top row: the picture');
  } finally {
    await b.close();
  }
});
