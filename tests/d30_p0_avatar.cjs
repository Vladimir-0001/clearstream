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

test('P0. never picked: the picture from the name, deterministic in the calm allowlisted palette', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ME } });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    // Face name.length % 4 ('sbx-member': 10 % 4 = 2), mapped into the calm non-red palette (every hue in auth.py).
    const palette = [175, 215, 130, 270, 28, 50];
    let hue = 0;
    for (const ch of 'sbx-member') hue = (hue * 31 + ch.charCodeAt(0)) % 360;
    const expected = palette[hue % palette.length];
    assert.deepEqual(await b.evaluate(shown), [`#i-face2 ${expected}`, `#i-face2 ${expected}`]);
  } finally {
    await b.close();
  }
});

test('P0. 2-part picker (12 unique icons + 8 colors, zero duplicates): saves icon and color at once and across reload', { skip }, async () => {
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
      const faces = [...document.querySelectorAll('#avatar-pick .avatar-faces button')];
      const colors = [...document.querySelectorAll('#avatar-pick .avatar-colors button')];
      return {
        open: !document.querySelector('#avatar-pick').hidden,
        faceCount: faces.length,
        colorCount: colors.length,
        faceLabels: faces.map((x) => x.getAttribute('aria-label')),
        faceHrefs: faces.map((x) => x.querySelector('use')?.getAttribute('href')),
        faceHues: faces.map((x) => x.querySelector('.av')?.style.getPropertyValue('--hue')),
        colorLabels: colors.map((x) => x.getAttribute('aria-label')),
        focused: faces.includes(document.activeElement) || `${document.activeElement.tagName}#${document.activeElement.id}`,
        named: document.querySelector('#menu-avatar').getAttribute('aria-label'),
      };
    });
    assert.equal(grid.named, 'Choose your picture', 'before: the picture was a span, aria-hidden, that did nothing');
    assert.equal(grid.open, true);
    assert.equal(grid.faceCount, 12, '12 unique icons');
    assert.equal(grid.colorCount, 8, '8 distinct color swatches');
    assert.equal(new Set(grid.faceHrefs).size, 12, 'ZERO repeated icons');
    assert.equal(new Set(grid.faceLabels).size, 12, 'each icon has a distinct label');
    assert.equal(new Set(grid.faceHues).size, 1, 'all 12 icons are tinted with the active hue');
    assert.deepEqual(grid.colorLabels, ['Red', 'Orange', 'Gold', 'Green', 'Teal', 'Blue', 'Purple', 'Pink']);
    assert.equal(grid.focused, true, 'the keyboard and the remote land in the icon grid');

    // Click an icon (Rocket = face 6): saves at once with current hue.
    const startHue = grid.faceHues[0];
    await b.evaluate(() => document.querySelector('#avatar-pick .avatar-faces [aria-label="Rocket"]').click());
    await b.waitFor(() => document.querySelector('.avatar-btn .av use')?.getAttribute('href') === '#i-face6'
      && document.querySelector('#avatar-saved')?.textContent === 'Picture saved', { what: 'icon saved' });
    assert.equal(saved, `6:${startHue}`, 'icon click saves "${newFace}:${currentHue}"');

    // Click a color swatch (Green = 130): saves at once, re-tints all 12 icons in place.
    await b.evaluate(() => document.querySelector('#avatar-pick .avatar-colors [aria-label="Green"]').click());
    await b.waitFor(() => document.querySelector('.avatar-btn .av')?.style.getPropertyValue('--hue') === '130'
      && document.querySelector('#avatar-pick .avatar-colors [aria-checked="true"]')?.getAttribute('aria-label') === 'Green',
    { what: 'color saved' });
    assert.equal(saved, '6:130', 'color click saves "${currentFace}:${newHue}"');
    assert.deepEqual(await b.evaluate(shown), ['#i-face6 130', '#i-face6 130'], 'the top bar and the account menu');
    const tinted = await b.evaluate(() => [...document.querySelectorAll('#avatar-pick .avatar-faces .av')].map((x) => x.style.getPropertyValue('--hue')));
    assert.ok(tinted.every((x) => x === '130'), 'all 12 icons re-tinted to Green (130)');
    assert.equal(await b.evaluate(() => document.querySelector('#avatar-pick .avatar-faces [aria-checked="true"]')?.getAttribute('aria-label')), 'Rocket');

    // A reload: the NAS's answer, not this page's memory (nor this device's: its storage is cleared first).
    await b.evaluate(() => { localStorage.clear(); window.oldPage = true; });
    await b.send('Page.reload', {});
    await b.waitFor(() => !window.oldPage && !!document.querySelector('.avatar-btn .av'), { what: 'the picture after a reload' });
    assert.deepEqual(await b.evaluate(shown), ['#i-face6 130', '#i-face6 130']);
  } finally {
    await b.close();
  }
});

test('P0 review. arrows move across icons and into colors; broken pictures of other accounts fall back', { skip }, async () => {
  const accounts = ['ana', 'ben', 'cy', 'dee', 'eli'].map((username, i) => ({ username, avatar: [7, '12:0', '99:999', null, '11:28'][i], asks: false }));
  const b = await launch({ answers: { '/api/auth/session': { ...ME, avatar: '0:175', accounts } } });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    // Broken stored pictures (7, '12:0', '99:999') fall back to name's face 0..3; valid 2-digit '11:28' renders #i-face11.
    const switchers = await b.evaluate(() => [...document.querySelectorAll('#menu-switch .menu-item:not(:last-child) .av use')].map((u) => u.getAttribute('href')));
    assert.equal(switchers.length, 5, 'Switch account: the other 5 of 6 names');
    assert.ok(switchers.slice(0, 4).every((href) => /^#i-face[0-3]$/.test(href)), switchers.join(' '));
    assert.equal(switchers[4], '#i-face11', 'valid 2-digit face 11 renders cleanly');
    await b.evaluate(openPicker);
    const label = () => document.activeElement.getAttribute('aria-label');
    assert.equal(await b.evaluate(label), 'Smiling', 'the current icon has the focus');
    await b.key('ArrowRight');
    assert.equal(await b.evaluate(label), 'Laughing');
    await b.key('ArrowDown');
    assert.equal(await b.evaluate(label), 'Film', 'down a row (6 icons a row): face 1 -> face 7');
    await b.key('ArrowDown');
    assert.equal(await b.evaluate(() => document.activeElement.closest('.avatar-colors') !== null), true, 'down off bottom icon row enters color swatches');
    const colorBefore = await b.evaluate(label);
    await b.key('ArrowRight');
    assert.notEqual(await b.evaluate(label), colorBefore, 'right arrow moves to next color swatch');
    await b.key('ArrowUp');
    assert.equal(await b.evaluate(() => document.activeElement.closest('.avatar-faces') !== null), true, 'up from colors returns to bottom icon row');
    await b.key('ArrowUp');
    await b.key('ArrowUp');
    assert.equal(await b.evaluate(label), 'Choose your picture', 'up off top icon row focuses #menu-avatar');
  } finally {
    await b.close();
  }
});

test('P0 review r2. rapid icon+color clicks merge without lost update, ignore stale response, and never reopen after dismiss', { skip }, async () => {
  const sent = [];
  const gates = [];
  let notifyGate = null;
  const waitGate = (n) => new Promise((resolve) => {
    const check = () => { if (gates.length >= n) { notifyGate = null; resolve(); } else notifyGate = check; };
    check();
  });
  const answers = {
    '/api/auth/session': { ...ME, avatar: '0:175' },
    '/api/auth/avatar': (req) => new Promise((resolve) => {
      sent.push(req.body.avatar);
      gates.push((body = { ...ME, avatar: req.body.avatar }) => resolve(body));
      notifyGate?.();
    }),
  };
  const b = await launch({ answers });
  const flush = () => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    await b.evaluate(openPicker);

    // Click Rocket (6), then immediately click Green (130) BEFORE the first PUT returns.
    await b.evaluate(() => {
      document.querySelector('#avatar-pick .avatar-faces [aria-label="Rocket"]').click();
      document.querySelector('#avatar-pick .avatar-colors [aria-label="Green"]').click();
    });
    await waitGate(2);

    assert.deepEqual(sent, ['6:175', '6:130'], 'second click merges pending face 6 with new hue 130 (before: sent 0:130)');

    // Resolve out-of-order: second request finishes first, then stale first request finishes late.
    gates[1]();
    await b.waitFor(() => document.querySelector('.avatar-btn .av use')?.getAttribute('href') === '#i-face6'
      && document.querySelector('.avatar-btn .av')?.style.getPropertyValue('--hue') === '130'
      && document.querySelector('#avatar-saved')?.textContent === 'Picture saved', { what: 'second pick applied' });
    gates[0]();
    await flush();
    assert.deepEqual(await b.evaluate(shown), ['#i-face6 130', '#i-face6 130'], 'stale first response must not clobber 6:130');

    // Now click Crown (9), then immediately dismiss #account-menu while PUT is in flight.
    await b.evaluate(() => {
      document.querySelector('#avatar-pick .avatar-faces [aria-label="Crown"]').click();
      document.querySelector('#account-menu').hidePopover();
    });
    await waitGate(3);
    assert.equal(sent[2], '9:130');
    gates[2]();
    await b.waitFor(() => document.querySelector('.avatar-btn .av use')?.getAttribute('href') === '#i-face9', { what: 'third pick saved' });
    await flush();
    const afterDismiss = await b.evaluate(() => ({
      menuOpen: document.querySelector('#account-menu').matches(':popover-open'),
      pickerFocused: document.querySelector('#avatar-pick').contains(document.activeElement),
    }));
    assert.equal(afterDismiss.menuOpen, false, 'dismissed menu stays closed');
    assert.equal(afterDismiss.pickerFocused, false, 'completion must not steal focus into hidden menu');
    assert.equal(await b.evaluate(() => document.querySelector('#avatar-pick').hidden), true, 'closing #account-menu collapses #avatar-pick');

    // Reopen picker fresh after menu dismiss, then toggle #menu-avatar closed mid-flight: stays closed on completion.
    await b.evaluate(openPicker);
    await b.evaluate(() => {
      document.querySelector('#avatar-pick .avatar-faces [aria-label="Moon"]').click();
      document.querySelector('#menu-avatar').click();
    });
    await waitGate(4);
    assert.equal(sent[3], '10:130', 'reopened picker uses fresh saved state (hue 130)');
    gates[3]();
    await b.waitFor(() => document.querySelector('.avatar-btn .av use')?.getAttribute('href') === '#i-face10', { what: 'fourth pick saved' });
    await flush();
    assert.equal(await b.evaluate(() => document.querySelector('#avatar-pick').hidden), true, 'closed picker stays closed when in-flight PUT finishes');
  } finally {
    await b.close();
  }
});

test('P0 review r3. mid-flight account switch ignores stale avatar PUT from previous account', { skip }, async () => {
  const gates = [];
  let notifyGate = null;
  const waitGate = (n) => new Promise((resolve) => {
    const check = () => { if (gates.length >= n) { notifyGate = null; resolve(); } else notifyGate = check; };
    check();
  });
  const ANNA = { authenticated: true, setup_required: false, username: 'sbx-anna', csrf_token: 'anna-csrf', admin: false, avatar: '5:270', accounts: [{ username: 'sbx-member', avatar: '0:175', asks: false }] };
  const answers = {
    '/api/auth/session': { ...ME, avatar: '0:175', accounts: [{ username: 'sbx-anna', avatar: '5:270', asks: false }] },
    '/api/auth/avatar': (req) => new Promise((resolve) => {
      gates.push(() => resolve({ ...ME, avatar: req.body.avatar }));
      notifyGate?.();
    }),
    '/api/auth/switch': () => ANNA,
  };
  const b = await launch({ answers });
  const flush = () => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    await b.evaluate(openPicker);

    // Click Lightning (11) as sbx-member, then switch to sbx-anna while PUT /api/auth/avatar is still in flight.
    await b.evaluate(() => {
      document.querySelector('#avatar-pick .avatar-faces [aria-label="Lightning"]').click();
      document.querySelector('#menu-switch [aria-label="Switch to sbx-anna"]').click();
    });
    await waitGate(1);
    await b.waitFor(() => document.querySelector('#menu-username')?.textContent === 'sbx-anna', { what: 'switched to sbx-anna' });

    // Resolve stale sbx-member avatar PUT after switching to sbx-anna: must NOT clobber sbx-anna!
    gates[0]();
    await flush();
    const after = await b.evaluate(() => ({
      user: document.querySelector('#menu-username')?.textContent,
      shown: [...document.querySelectorAll('.avatar-btn .av, #menu-avatar .av')].map((av) =>
        `${av.querySelector('use').getAttribute('href')} ${av.style.getPropertyValue('--hue')}`),
      pickerHidden: document.querySelector('#avatar-pick').hidden,
    }));
    assert.equal(after.user, 'sbx-anna', 'stale PUT must not clobber active account username/CSRF');
    assert.deepEqual(after.shown, ['#i-face5 270', '#i-face5 270'], 'stale PUT must not overwrite sbx-anna avatar');
    assert.equal(after.pickerHidden, true, 'picker stays closed after switch');
  } finally {
    await b.close();
  }
});

test('P0 review r2. mobile account menu has zero horizontal overflow before and after opening avatar picker (390x844 and 375x667)', { skip }, async () => {
  const accounts = [
    { username: 'sbx-anna', avatar: '5:270', asks: false },
    { username: 'sbx-benjamin-long-name', avatar: '1:28', asks: false },
    { username: 'sbx-charlie', avatar: '6:175', asks: false },
  ];
  for (const viewport of [{ width: 390, height: 844 }, { width: 375, height: 667 }]) {
    const b = await launch({
      viewport,
      mobile: true,
      answers: { '/api/auth/session': { ...ME, avatar: '6:175', accounts } },
    });
    try {
      await b.open('#/home');
      await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
      await b.evaluate(async () => {
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        document.querySelector('#account-menu').showPopover();
      });
      const checkOverflow = () => {
        const menu = document.querySelector('#account-menu');
        const cs = getComputedStyle(menu);
        return {
          menuScrollW: menu.scrollWidth,
          menuClientW: menu.clientWidth,
          docScrollW: document.documentElement.scrollWidth,
          innerW: window.innerWidth,
          overflowX: cs.overflowX,
          touchAction: cs.touchAction,
          overscrollBehavior: cs.overscrollBehavior,
        };
      };
      const before = await b.evaluate(checkOverflow);
      assert.equal(before.overflowX, 'hidden', `${viewport.width} before picker: overflow-x must be hidden`);
      assert.equal(before.touchAction, 'pan-y', `${viewport.width} before picker: touch-action must be pan-y`);
      assert.ok(before.menuScrollW <= before.menuClientW, `${viewport.width} before picker: menu horizontal overflow ${before.menuScrollW} > ${before.menuClientW}`);
      assert.ok(before.docScrollW <= before.innerW, `${viewport.width} before picker: page horizontal overflow ${before.docScrollW} > ${before.innerW}`);

      // Now open the avatar picker inside the mobile account menu and verify zero horizontal overflow.
      await b.evaluate(async () => {
        document.querySelector('#menu-avatar').click();
        while (!document.querySelector('#avatar-pick .avatar-faces button')) {
          await new Promise((r) => requestAnimationFrame(r));
        }
      });
      const after = await b.evaluate(checkOverflow);
      assert.equal(after.overflowX, 'hidden', `${viewport.width} with picker: overflow-x must be hidden`);
      assert.equal(after.touchAction, 'pan-y', `${viewport.width} with picker: touch-action must be pan-y`);
      assert.ok(after.menuScrollW <= after.menuClientW, `${viewport.width} with picker: menu horizontal overflow ${after.menuScrollW} > ${after.menuClientW}`);
      assert.ok(after.docScrollW <= after.innerW, `${viewport.width} with picker: page horizontal overflow ${after.docScrollW} > ${after.innerW}`);
    } finally {
      await b.close();
    }
  }
});
