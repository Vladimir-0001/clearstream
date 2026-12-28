'use strict';
// Bug #268 (docs/UI.md "Card previews: computers only"). Run: node --test tests/b268_touch_no_preview.cjs
// On the test iPhone a closed player put focus back on its Continue watching card; the focus matched :focus-visible,
// so the card's muted 6 s preview clip looped under Home and the phone's system log showed an audio-session stop/start
// every 6 s. A device without hover now never previews; a computer (mouse or keyboard) still does. Each test runs the
// real attachCardPreview from app.js with a tiny DOM and a hand-run timer, and counts the <video> elements it creates.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const SOURCE = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at + from.length);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};

function el(tag) {
  const node = {
    tag, kids: [], listeners: {}, attrs: {}, isConnected: true, focusVisible: false,
    classList: { add() {}, remove() {} },
    addEventListener(type, fn) { (node.listeners[type] ??= []).push(fn); },
    dispatch(type, event = {}) { for (const fn of node.listeners[type] ?? []) fn(event); },
    append(...kids) { node.kids.push(...kids); },
    matches: (sel) => sel === ':focus-visible' && node.focusVisible,
  };
  return node;
}

function world({ hover }) {
  const videos = [];
  const timers = new Map();
  let nextTimer = 1;
  const document = {
    hidden: false, dialogOpen: false,
    querySelector: (sel) => (sel === 'dialog[open]' && document.dialogOpen ? {} : null),
    addEventListener() {},
  };
  const h = (tag, attrs) => {
    const v = el(tag);
    Object.assign(v, { attrs, played: 0, play() { v.played += 1; return Promise.resolve(); }, pause() {},
      removeAttribute() {}, load() {}, remove() {} });
    if (tag === 'video') videos.push(v);
    return v;
  };
  const context = {
    document, h, console,
    navigator: {},
    matchMedia: (q) => ({ matches: q === '(hover: hover)' ? hover : false }),
    IntersectionObserver: class { observe() {} disconnect() {} },
    setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
    clearTimeout: (id) => timers.delete(id),
  };
  vm.createContext(context);
  const start = SOURCE.indexOf('let activeCardPreview');
  assert.ok(start >= 0, 'app.js declares activeCardPreview');
  const decl = SOURCE.slice(start, SOURCE.indexOf('\n', start));
  vm.runInContext(`${decl}\n${between('function stopCardPreview() {', '\nfunction attachCardPreview')}\n`
    + `${between('function attachCardPreview(card, poster, item) {', '\n}\n')}\n}\nthis.attachCardPreview = attachCardPreview;`,
  context);
  const runTimers = () => { const due = [...timers.values()]; timers.clear(); for (const fn of due) fn(); };
  const card = el('a');
  const poster = el('div');
  context.attachCardPreview(card, poster, { id: 7, mtime: 1 });
  return { card, poster, videos, document, runTimers };
}

// The player closes and focus lands back on the card that opened it (the 12-27 iPhone repro).
function closePlayerOntoCard(w) {
  w.document.dialogOpen = true;
  w.card.dispatch('blur');
  w.document.dialogOpen = false;
  w.card.focusVisible = true;
  w.card.dispatch('focus');
  w.runTimers();
}

test('#268: a device without hover never creates a preview clip, also after a player closes onto the card', () => {
  const w = world({ hover: false });
  closePlayerOntoCard(w);
  w.card.dispatch('pointerenter', { pointerType: 'touch' });
  w.runTimers();
  w.card.dispatch('pointerenter', { pointerType: 'mouse' }); // iOS can report a compatibility "mouse" pointer
  w.runTimers();
  assert.equal(w.videos.length, 0, 'a touch device created a card preview <video>');
  assert.equal(w.poster.kids.length, 0);
});

test('#268: a computer still previews on mouse hover', () => {
  const w = world({ hover: true });
  w.card.dispatch('pointerenter', { pointerType: 'mouse' });
  w.runTimers();
  assert.equal(w.videos.length, 1);
  assert.equal(w.videos[0].played, 1);
  assert.equal(w.videos[0].attrs.muted, true);
  assert.equal(w.poster.kids[0], w.videos[0]);
});

test('#268: a computer still previews on keyboard focus, and not while a dialog is open', () => {
  const w = world({ hover: true });
  w.document.dialogOpen = true;
  w.card.focusVisible = true;
  w.card.dispatch('focus');
  w.runTimers();
  assert.equal(w.videos.length, 0, 'no preview under an open dialog');
  w.document.dialogOpen = false;
  w.card.dispatch('blur');
  w.card.dispatch('focus');
  w.runTimers();
  assert.equal(w.videos.length, 1);
});
