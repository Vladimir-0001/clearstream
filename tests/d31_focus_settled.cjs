'use strict';
// Day 31 (docs/UI.md "Day 31: focus once the page has settled"). route() puts the focus on #main the frame after a page
// change; anything that wanted the focus raced it. The real web app in headless Chrome (WebKit: checked on a fresh
// install, docs/UI.md): the link page's code box keeps the focus it was given; a field someone is typing in keeps it
// across a page change; a page change with nothing focused still starts at #main (screen readers), and so does leaving
// a page while one of its own fields has the focus (the review of #395, B1).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_focus_settled.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const settled = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r)))));
const focused = (b) => b.evaluate(() => document.activeElement?.id || document.activeElement?.tagName);

test('the link page\'s code box keeps the focus (before: the page\'s own move took it to #main)', { skip }, async () => {
  const b = await launch({});
  try {
    await b.open('#/home');
    await settled(b);
    await b.evaluate(() => { location.hash = '#/link'; });
    await b.waitFor(() => !document.querySelector('#view-link').hidden, { what: 'the link page' });
    await settled(b);
    assert.equal(await focused(b), 'link-code');
  } finally {
    await b.close();
  }
});

test('a field someone is typing in keeps the focus across a page change; with nothing focused it starts at #main', { skip }, async () => {
  const b = await launch({ viewport: { width: 1280, height: 800 } });
  try {
    await b.open('#/home');
    await settled(b);
    await b.evaluate(() => { document.querySelector('#global-q').focus(); location.hash = '#/watchlist'; });
    await b.waitFor(() => !document.querySelector('#view-watchlist').hidden, { what: 'My List' });
    await settled(b);
    assert.equal(await focused(b), 'global-q', 'before: #main, the box lost mid-word');
    await b.evaluate(() => { document.activeElement.blur(); location.hash = '#/library'; });
    await b.waitFor(() => !document.querySelector('#view-library').hidden, { what: 'Library' });
    await settled(b);
    assert.equal(await focused(b), 'main', 'the new page\'s start, as before');
  } finally {
    await b.close();
  }
});

test('leaving a page from one of its own fields starts the next at #main (before: <body>, the hidden field counted)', { skip }, async () => {
  const b = await launch({ viewport: { width: 1280, height: 800 } });
  try {
    await b.open('#/home');
    await settled(b);
    await b.evaluate(() => { location.hash = '#/library'; });
    await b.waitFor(() => !document.querySelector('#view-library').hidden, { what: 'Library' });
    await settled(b);
    await b.evaluate(() => { document.querySelector('#library-q').focus(); history.back(); });
    await b.waitFor(() => !document.querySelector('#view-home').hidden, { what: 'Home again (Back)' });
    await settled(b);
    assert.equal(await focused(b), 'main', 'Back from the library\'s search box');
    // A checkbox still shown (outside the pages) has the focus: not typing, so the page change still moves it (N2).
    await b.evaluate(() => { const c = Object.assign(document.createElement('input'), { type: 'checkbox', id: 'probe' }); document.body.append(c); c.focus(); location.hash = '#/watchlist'; });
    await b.waitFor(() => !document.querySelector('#view-watchlist').hidden, { what: 'My List' });
    await settled(b);
    assert.equal(await focused(b), 'main', 'a checkbox is not typing (N2)');
  } finally {
    await b.close();
  }
});
