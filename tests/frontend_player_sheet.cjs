// Frontend-perf (round 4): Play pressed on the title sheet. The sheet stays open under the player but is covered
// (inert, not painted) while it plays, and Escape/Back returns to it with focus on its Play button, also when the
// sheet rebuilt that button meanwhile. Run: node --test tests/frontend_player_sheet.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `slice ${from}`);
  return source.slice(start, end);
};

// A minimal DOM: elements with classes, attributes, children, events and focus.
function makeDom() {
  const doc = { activeElement: null, fullscreenElement: null, images: [] }; // images: presentPlayer's holdArt (day 27)
  class El {
    constructor(tag, { id = '', cls = '', label = null } = {}) {
      Object.assign(this, { tag, id, children: [], parent: null, open: false, inert: false, listeners: {}, attrs: {} });
      this.classes = new Set(cls.split(' ').filter(Boolean));
      if (label) this.attrs['aria-label'] = label;
      this.classList = {
        toggle: (c, on) => (on ? this.classes.add(c) : this.classes.delete(c)),
        contains: (c) => this.classes.has(c),
        add: (c) => this.classes.add(c),
        remove: (c) => this.classes.delete(c),
      };
    }
    get isConnected() { let n = this; while (n.parent) n = n.parent; return n === root; }
    append(...kids) { for (const k of kids) { k.parent = this; this.children.push(k); } }
    replaceChildren(...kids) {
      for (const k of this.children) {
        k.parent = null;
        if (doc.activeElement && (doc.activeElement === k || k.contains(doc.activeElement))) doc.activeElement = root.body;
      }
      this.children = []; this.append(...kids);
    }
    contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
    all() { return this.children.flatMap((k) => [k, ...k.all()]); }
    getAttribute(name) { return this.attrs[name] ?? null; }
    querySelectorAll(sel) {
      if (sel === 'button[aria-label]') return this.all().filter((e) => e.tag === 'button' && e.attrs['aria-label']);
      throw new Error(`unsupported selector ${sel}`);
    }
    querySelector(sel) {
      if (sel === '.primary-slot button') return this.all().find((e) => e.tag === 'button' && e.parent?.classes.has('primary-slot')) ?? null;
      if (sel === '.dialog-close') return this.all().find((e) => e.classes.has('dialog-close')) ?? null;
      throw new Error(`unsupported selector ${sel}`);
    }
    focus() {
      if (!this.isConnected) return;
      for (let n = this; n; n = n.parent) if (n.inert) return; // inert content can't take focus
      doc.activeElement = this;
    }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    dispatch(type) { for (const fn of this.listeners[type] || []) fn({ type, target: this, preventDefault() {} }); }
    showModal() { this.open = true; }
    close() { if (!this.open) return; this.open = false; this.dispatch('close'); }
  }
  const root = new El('html');
  root.body = new El('body');
  root.append(root.body);
  doc.activeElement = root.body;
  const sheet = new El('dialog', { id: 'title-dialog', cls: 'sheet title-sheet' });
  const close = new El('button', { cls: 'dialog-close', label: 'Close' });
  const slot = new El('span', { cls: 'primary-slot' });
  const play = new El('button', { cls: 'btn btn-primary', label: 'Play' });
  slot.append(play);
  sheet.append(close, slot);
  const player = new El('dialog', { id: 'player-dialog', cls: 'player' });
  const playerSlot = new El('div', { id: 'player-slot' });
  player.append(playerSlot);
  root.body.append(sheet, player);
  const byId = { '#title-dialog': sheet, '#player-dialog': player, '#player-slot': playerSlot };
  return { El, doc, root, sheet, slot, play, close, player, $: (sel) => byId[sel] };
}

function context(dom, extra = {}) {
  const calls = [];
  const ctx = vm.createContext({
    document: dom.doc, console,
    artImages: new Set(),
    window: { scrollY: 0, scrollTo: (x, y) => calls.push(['scrollTo', y]) },
    $: dom.$, $$: () => [dom.sheet, dom.player],
    parseHash: () => ({ params: new URLSearchParams('title=movie/tt1') }),
    showOverlay: (k) => calls.push(['overlay', k]),
    state: { sheet: { key: 'movie/tt1' }, view: 'home', titleSeq: 0 },
    closeSheet: () => calls.push(['closeSheet']),
    dropOverlay: (k) => calls.push(['drop', k]),
    loadContinue: () => calls.push(['loadContinue']),
    loadNewEpisodes: () => calls.push(['loadNewEpisodes']),
    refreshAvailability: () => Promise.resolve(),
    setTimeout,
    ...extra,
  });
  vm.runInContext(slice('function presentPlayer(dialog) {', '// `known` ({ title, subtitle })'), ctx);
  // Day 31: a closed dialog gives its opener the focus through focusWhenSettled (docs/UI.md).
  vm.runInContext(slice('let routeFocusDue = false;', '// Day 29 P0 (showActive)'), ctx);
  vm.runInContext(slice('$$("dialog").forEach((dialog) => {', '// The session check (startApp'), ctx);
  return { ctx, calls };
}

test('opening the player over the title sheet covers it (inert, .is-covered) before the player is shown', () => {
  const dom = makeDom();
  dom.sheet.open = true;
  let atShow = null;
  dom.player.showModal = function () { atShow = { covered: dom.sheet.classes.has('is-covered'), inert: dom.sheet.inert }; this.open = true; };
  const { ctx } = context(dom);
  ctx.presentPlayer(dom.player);
  assert.deepEqual(atShow, { covered: true, inert: true });
  assert.equal(dom.sheet.open, true, 'the sheet stays open for Back');
});

test('a player opened with no sheet open covers nothing', () => {
  const dom = makeDom();
  const { ctx } = context(dom);
  ctx.presentPlayer(dom.player);
  assert.equal(dom.sheet.classes.has('is-covered'), false);
  assert.equal(dom.sheet.inert, false);
});

test('closing the player uncovers the sheet and focuses the Play button that opened it', async () => {
  const dom = makeDom();
  dom.sheet.open = true;
  const { ctx, calls } = context(dom);
  dom.play.focus();
  dom.player._opener = dom.play;
  ctx.presentPlayer(dom.player);
  dom.doc.activeElement = dom.player; // focus moved into the player
  dom.player.close();
  assert.equal(dom.sheet.classes.has('is-covered'), false);
  assert.equal(dom.sheet.inert, false);
  assert.equal(dom.doc.activeElement, dom.play);
  assert.ok(calls.some(([k, v]) => k === 'drop' && v === 'watch'));
});

test('focus comes back to the rebuilt Play button when the sheet refresh replaced it (was: <body>)', async () => {
  const dom = makeDom();
  dom.sheet.open = true;
  let replaced = null;
  const refreshAvailability = () => {
    // What renderTitle's update() does after the refresh: a new button in the primary slot.
    replaced = new dom.El('button', { cls: 'btn btn-primary', label: 'Play' });
    dom.slot.replaceChildren(replaced);
    return Promise.resolve();
  };
  const { ctx } = context(dom, { refreshAvailability });
  dom.player._opener = dom.play;
  ctx.presentPlayer(dom.player);
  dom.player.close();
  assert.equal(dom.doc.activeElement, dom.root.body, 'the old button is gone, so focus fell out');
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(dom.doc.activeElement, replaced);
});

test('a relabelled replacement (Play became Resume) falls back to the sheet main action, then its close button', () => {
  const dom = makeDom();
  const { ctx } = context(dom);
  const gone = new dom.El('button', { label: 'Play' });
  dom.play.attrs['aria-label'] = 'Resume';
  assert.equal(ctx.sheetFocusTarget(dom.sheet, gone), dom.play, 'primary slot button');
  assert.equal(ctx.sheetFocusTarget(dom.sheet, dom.play), dom.play, 'a connected opener is kept');
  dom.slot.replaceChildren();
  assert.equal(ctx.sheetFocusTarget(dom.sheet, gone), dom.close);
  assert.equal(ctx.sheetFocusTarget(dom.sheet, null), dom.close, 'a reloaded watch link has no opener');
});

test('the refresh does not steal focus when the player was reopened or the viewer already moved on', async () => {
  const dom = makeDom();
  dom.sheet.open = true;
  let release;
  const { ctx } = context(dom, { refreshAvailability: () => new Promise((resolve) => { release = resolve; }) });
  dom.player._opener = dom.play;
  ctx.presentPlayer(dom.player);
  dom.player.close();
  dom.close.focus(); // the viewer tabbed to Close
  release();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(dom.doc.activeElement, dom.close);
});

test('a sheet closed while covered never reopens covered', () => {
  const dom = makeDom();
  dom.sheet.open = true;
  const { ctx } = context(dom);
  ctx.presentPlayer(dom.player);
  dom.sheet.close(); // e.g. navigation closed it under the player
  assert.equal(dom.sheet.classes.has('is-covered'), false);
  assert.equal(dom.sheet.inert, false);
});

test('a player reopened before its close event ran keeps the sheet covered', () => {
  const dom = makeDom();
  dom.sheet.open = true;
  const { ctx } = context(dom);
  ctx.presentPlayer(dom.player);
  dom.player.open = false; // closed ...
  ctx.presentPlayer(dom.player); // ... and opened again (Try again) before the queued close event fired
  dom.player.dispatch('close');
  assert.equal(dom.sheet.classes.has('is-covered'), true);
  assert.equal(dom.sheet.inert, true);
});

// Every block whose selector is exactly `selector` (it may be declared in several sections), joined.
const rule = (selector) => {
  const blocks = [];
  for (let at = css.indexOf(`${selector} {`); at >= 0; at = css.indexOf(`${selector} {`, at + 1))
    if (/(^|\n)\s*$/.test(css.slice(Math.max(0, at - 40), at))) blocks.push(css.slice(at, css.indexOf('}', at)));
  assert.ok(blocks.length, selector);
  return blocks.join('\n');
};

test('CSS: a covered sheet and its dim are not painted, and it is never content-visibility: hidden (Chrome 142 crash)', () => {
  assert.match(rule('.title-sheet.is-covered'), /visibility:\s*hidden/);
  assert.match(rule('.title-sheet.is-covered::backdrop'), /display:\s*none/);
  assert.doesNotMatch(rule('.title-sheet.is-covered'), /content-visibility|display:\s*none/);
});

test('CSS: the start-of-playback pills over the video carry no backdrop-filter', () => {
  for (const selector of ['.player-note', '.player-resumed']) assert.doesNotMatch(rule(selector), /backdrop-filter\s*:/, selector);
});

test('CSS: the player spinner animates only while it is shown (it kept the compositor busy for the whole film)', () => {
  const base = rule('.player-spinner');
  assert.match(base, /animation:\s*player-spin [^;]*\bpaused;/);
  assert.match(rule('.player-stage.is-loading .player-spinner'), /animation-play-state:\s*running/);
});
