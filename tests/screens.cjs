// Static Play (docs/SCREENS-CLIENT.md): the web app's side, app/static/screens.js, without a browser. A small DOM
// (below) and app.js's own h() render "Play on"; a fake server answers POST /api/screens (list, open, pause, resume,
// back, forward) and GET /api/media/{id}; node:test's mock timers move the clock (the 4 s refresh while the picker is
// open, the 900 ms wait after a resume). The shared listener (screens-listen.js) has its own tests in
// apps/tv-web/tests/staticplay.test.js: here ClearstreamScreens is a stand-in that keeps the adapter and sends as the
// real one does.
'use strict';
const test = require('node:test');
const { mock } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const APP = fs.readFileSync(path.join(__dirname, '../app/static/app.js'), 'utf8');
const between = (a, b) => { const i = APP.indexOf(a), j = APP.indexOf(b, i); assert.ok(i >= 0 && j > i, `${a} .. ${b}`); return APP.slice(i, j); };
const H_SRC = between('function h(', '// Icons come from');
const SELF = '0'.repeat(32), A = 'a'.repeat(32), B = 'b'.repeat(32), C = 'c'.repeat(32), PLAY = 'f'.repeat(32);

// ---- a small DOM: what screens.js and h() touch --------------------------------------------------------------------
function makeDocument() {
  const doc = { hidden: false, activeElement: null, listeners: {} };
  // #245: the chip reads the screens list ahead on a press anywhere and on coming back to the page.
  doc.addEventListener = (type, fn) => { (doc.listeners[type] ??= []).push(fn); };
  doc.fire = (type) => (doc.listeners[type] || []).forEach((fn) => fn({ type }));
  const camel = (k) => k.replace(/-(\w)/g, (_, c) => c.toUpperCase());
  class El {
    constructor(tag) { this.tag = tag.toLowerCase(); this.attrs = new Map(); this.dataset = {}; this.nodes = []; this.parent = null; this.listeners = {}; this.popoverOpen = false; }
    get className() { return this.attrs.get('class') || ''; }
    get classList() {
      const list = () => this.className.split(/\s+/).filter(Boolean);
      const set = (xs) => this.setAttribute('class', xs.join(' '));
      return {
        contains: (c) => list().includes(c),
        toggle: (c, on = !list().includes(c)) => { set(list().filter((x) => x !== c).concat(on ? [c] : [])); return on; },
      };
    }
    set className(v) { this.attrs.set('class', String(v)); }
    setAttribute(k, v) { v = String(v); this.attrs.set(k, v); if (k.startsWith('data-')) this.dataset[camel(k.slice(5))] = v; }
    getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
    hasAttribute(k) { return this.attrs.has(k); }
    removeAttribute(k) { this.attrs.delete(k); if (k.startsWith('data-')) delete this.dataset[camel(k.slice(5))]; }
    get id() { return this.getAttribute('id') || ''; }
    get hidden() { return this.attrs.has('hidden'); }
    set hidden(v) { if (v) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); }
    get disabled() { return this.attrs.has('disabled'); }
    get open() { return this.attrs.has('open'); }
    get children() { return this.nodes.filter((n) => n instanceof El); }
    get textContent() { return this.nodes.map((n) => (n instanceof El ? n.textContent : n)).join(''); }
    set textContent(v) { this.nodes.forEach((n) => n instanceof El && this._detach(n)); this.nodes = v === '' ? [] : [String(v)]; }
    get isConnected() { let n = this; while (n.parent) n = n.parent; return n === doc.documentElement; }
    _detach(n) { if (n.contains(doc.activeElement)) doc.activeElement = doc.body; n.parent = null; }
    append(...cs) {
      for (const c of cs) {
        if (c instanceof El) { c.remove(); c.parent = this; this.nodes.push(c); } else this.nodes.push(String(c));
        if (c instanceof El && c.tag === 'link') queueMicrotask(() => c.dispatchEvent({ type: 'load' }));
      }
    }
    replaceChildren(...cs) { this.nodes.forEach((n) => n instanceof El && this._detach(n)); this.nodes = []; this.append(...cs); }
    remove() { if (!this.parent) return; this.parent.nodes = this.parent.nodes.filter((n) => n !== this); this.parent._detach(this); }
    contains(n) { for (let x = n; x; x = x.parent) if (x === this) return true; return false; }
    addEventListener(type, fn, opts) { (this.listeners[type] ??= []).push({ fn, once: !!opts?.once }); }
    dispatchEvent(ev) {
      ev.target ??= this;
      ev.stopPropagation ??= () => { ev.stopped = true; };
      for (let x = this; x && !ev.stopped; x = ev.bubbles ? x.parent : null) {
        for (const l of [...(x.listeners[ev.type] || [])]) {
          if (l.once) x.listeners[ev.type] = x.listeners[ev.type].filter((y) => y !== l);
          l.fn(ev);
        }
      }
    }
    click() { if (!this.disabled) this.dispatchEvent({ type: 'click', bubbles: true }); }
    // As a browser: a disabled button, or one in a closed dialog or under [hidden], takes no focus.
    focus() { if (this.disabled) return; for (let x = this; x; x = x.parent) if (x.hidden || (x.tag === 'dialog' && !x.open)) return; doc.activeElement = this; }
    showModal() { this.setAttribute('open', ''); }
    close() { if (!this.open) return; this.removeAttribute('open'); this.dispatchEvent({ type: 'close' }); }
    hidePopover() { this.popoverOpen = false; }
    matches(sel) { return sel.split(',').some((one) => this._one(one.trim())); }
    _one(sel) {
      const re = /^([a-z]+)?((?:#[\w-]+|\.[\w-]+|\[[\w-]+(?:=[\w-]+)?\]|:popover-open)*)$/i.exec(sel);
      if (!re) throw new Error(`unsupported selector ${sel}`);
      if (re[1] && re[1].toLowerCase() !== this.tag) return false;
      for (const [part] of re[2].matchAll(/#[\w-]+|\.[\w-]+|\[[\w-]+(?:=[\w-]+)?\]|:popover-open/g)) {
        if (part[0] === '#' && this.id !== part.slice(1)) return false;
        if (part[0] === '.' && !this.className.split(/\s+/).includes(part.slice(1))) return false;
        if (part === ':popover-open' && !this.popoverOpen) return false;
        if (part[0] === '[') {
          const [k, v] = part.slice(1, -1).split('=');
          if (!this.hasAttribute(k) || (v !== undefined && this.getAttribute(k) !== v)) return false;
        }
      }
      return true;
    }
    closest(sel) { for (let x = this; x; x = x.parent) if (x.matches(sel)) return x; return null; }
    querySelectorAll(sel) { const out = []; const walk = (e) => e.children.forEach((c) => { if (c.matches(sel)) out.push(c); walk(c); }); walk(this); return out; }
    querySelector(sel) { return this.querySelectorAll(sel)[0] ?? null; }
  }
  const make = (tag, attrs = {}, ...kids) => { const e = new El(tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); e.append(...kids); return e; };
  doc.documentElement = make('html');
  doc.head = make('head');
  doc.body = make('body');
  doc.documentElement.append(doc.head, doc.body);
  doc.activeElement = doc.body;
  doc.createElement = (tag) => new El(tag);
  doc.createElementNS = (_ns, tag) => new El(tag);
  doc.getElementById = (id) => doc.documentElement.querySelector(`#${id}`);
  doc.querySelector = (sel) => doc.documentElement.querySelector(sel);
  doc.querySelectorAll = (sel) => doc.documentElement.querySelectorAll(sel);
  // The page around it (index.html): the account menu's item and the empty Options menu.
  doc.body.append(
    make('button', { class: 'avatar-btn', type: 'button' }),
    make('div', { id: 'account-menu', popover: '' }, make('button', { id: 'menu-screens', class: 'menu-item', hidden: '' })),
    make('dialog', { id: 'player-dialog' }, make('div', { class: 'player-frame' }, make('div', { class: 'player-advanced' }))));
  return doc;
}

// ---- one page: the app's state, a fake server, and screens.js started as app.js starts it --------------------------
const flush = async () => { for (let i = 0; i < 40; i++) await new Promise((r) => setImmediate(r)); };
const fail = (status) => Object.assign(new Error(`HTTP ${status}`), { status });
let screensModule;

async function page({ server, signedIn = true, player = null } = {}) {
  const doc = makeDocument();
  const errors = [], asked = [], opened = [], toasts = [], events = [];
  globalThis.window = globalThis;
  globalThis.document = doc;
  globalThis.dispatchEvent = (e) => events.push(e.type);
  let adapter = null;
  globalThis.ClearstreamScreens = (a) => {
    adapter = a;
    return { send: (body) => { body.screen = SELF; return a.api('/api/screens', { method: 'POST', json: body, noAuthRedirect: true }); } };
  };
  const state = { generation: 1, username: signedIn ? 'sam' : null, csrf: signedIn ? 'csrf' : null, player };
  doc.getElementById('player-dialog').addEventListener('close', () => { state.player = null; });
  const api = async (p, opts) => {
    asked.push({ path: p, body: opts?.json ? { ...opts.json } : undefined });
    const r = await server(p, opts?.json || {});
    if (r instanceof Error) throw r;
    return r;
  };
  const h = new Function('document', 'artImages', `${H_SRC}; return h;`)(doc, new Set());
  const icon = (name) => h('svg', { class: 'icon', 'data-icon': name });
  const openPlayer = (...args) => { opened.push(args); };
  const toast = (message, kind = 'info') => { toasts.push([message, kind]); };
  const origError = console.error;
  console.error = (...a) => { errors.push(a.join(' ')); };
  screensModule ??= await import(path.resolve(__dirname, '../app/static/screens.js'));
  const running = screensModule.default({ h, api, toast, state, openPlayer, icon });
  await flush();
  const ret = await running;
  await flush();
  const lists = () => asked.filter((x) => x.path === '/api/screens' && x.body.action === 'list').length;
  const $ = (sel) => doc.querySelector(sel);
  const rows = () => doc.querySelectorAll('li.screen-row');
  const rowOf = (id) => rows().find((r) => r.dataset.screen === id);
  const tick = async (ms) => { mock.timers.tick(ms); await flush(); };
  return {
    doc, state, asked, opened, toasts, events, errors, ret, lists, $, rows, rowOf, tick,
    adapter: () => adapter,
    done: () => { console.error = origError; ret?.close(); assert.deepEqual(errors, [], 'no console error'); },
  };
}

const film = (id) => ({ id, title: `Film ${id}`, kind: 'video' });
function server(screens, extra = {}) {
  const s = { screens: typeof screens === 'function' ? screens : () => screens, ...extra };
  return async (p, body) => {
    if (p.startsWith('/api/media/')) return film(Number(p.slice(11)));
    if (body.action === 'list') return { self: SELF, screens: s.screens() };
    if (body.action === 'listen') return {};
    return s[body.action] ? s[body.action](body) : { ok: true, position: 0 };
  };
}
function playerOf(id = 7, { paused = false, at = 47.25, blocked = false } = {}) {
  const p = {
    item: { id }, el: { paused }, toggles: 0, seeks: [],
    here: () => at,
    toggle() { p.toggles++; if (!(blocked && p.el.paused)) p.el.paused = !p.el.paused; },
    seek(t) { p.seeks.push(t); },
  };
  return p;
}

test.beforeEach(() => mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 1_800_000_000_000 }));
test.afterEach(() => mock.timers.reset());

// ---- tests ---------------------------------------------------------------------------------------------------------
test('names tell look-alike screens apart in a steady order; said() is truthful per status', async () => {
  screensModule ??= await import(path.resolve(__dirname, '../app/static/screens.js'));
  const { names, said } = screensModule;
  assert.deepEqual(names([{ name: 'iPhone · Safari' }, { name: 'Living room TV' }, { name: 'iPhone · Safari' }]),
    ['iPhone · Safari 1', 'Living room TV', 'iPhone · Safari 2']);
  assert.match(said(fail(409), 'TV'), /^TV didn't take it/);
  assert.equal(said(fail(404), 'TV'), "TV isn't open any more.");
  assert.equal(said(fail(504), 'TV'), "TV didn't answer. Try again.");
  assert.equal(said(fail(0), 'TV'), "Can't reach Static right now.");
  assert.equal(said(fail(500), 'TV'), "That didn't work. Try again.");
});

test('signed in: one list asked at start; an /api/screens answer shows both buttons, a later 404 hides them', async () => {
  let gone = false;
  const pg = await page({ server: async (p, b) => (gone ? fail(404) : server([])(p, b)) });
  assert.equal(pg.lists(), 1);
  assert.equal(pg.$('#menu-screens').hidden, false);
  assert.equal(pg.$('#player-screens').hidden, false);
  gone = true;
  await pg.ret.listener.send({ action: 'listen' }).catch(() => {});
  assert.equal(pg.$('#menu-screens').hidden, true, 'an older server: hidden again');
  assert.equal(pg.$('#player-screens').hidden, true);
  pg.done();
});

test('an older server (404) or a signed-out page: the buttons stay hidden', async () => {
  const old = await page({ server: async () => fail(404) });
  assert.equal(old.$('#menu-screens').hidden, true);
  old.done();
  const out = await page({ server: server([]), signedIn: false });
  assert.equal(out.asked.length, 0, 'nothing is asked while signed out');
  assert.equal(out.$('#menu-screens').hidden, true);
  out.$('#menu-screens').click();
  assert.equal(out.$('#screens-dialog'), null, 'no picker while signed out');
  out.done();
});

test('the picker renders each screen by name, what it plays and its buttons, with no console error', async () => {
  const pg = await page({ server: server([
    { id: B, name: 'iPhone · Safari', media: null, position: 0, paused: true, play: null },
    { id: A, name: 'Living room TV', media: 5, position: 754.5, paused: false, play: PLAY },
    { id: C, name: 'iPhone · Safari', media: 5, position: 3725, paused: true, play: PLAY },
  ]) });
  pg.$('#account-menu').popoverOpen = true;
  pg.$('#menu-screens').click();
  await pg.tick(0);
  const dlg = pg.$('#screens-dialog');
  assert.ok(dlg?.open, 'opens as a modal');
  assert.equal(pg.$('#account-menu').popoverOpen, false, 'the account menu closes');
  assert.equal(dlg.getAttribute('aria-labelledby'), 'screens-title');
  assert.equal(pg.$('#screens-title').textContent, 'Your screens');
  assert.deepEqual(pg.rows().map((r) => r.querySelector('.screen-name').textContent),
    ['iPhone · Safari 1', 'iPhone · Safari 2', 'Living room TV']);
  assert.equal(pg.rowOf(A).querySelector('.screen-now').textContent, 'Playing · Film 5 · 12:34');
  assert.equal(pg.rowOf(C).querySelector('.screen-now').textContent, 'Paused · Film 5 · 1:02:05');
  assert.equal(pg.rowOf(B).querySelector('.screen-now').textContent, 'Ready to play');
  assert.deepEqual(pg.rowOf(A).querySelectorAll('button').map((b) => b.dataset.act), ['pause', 'back', 'forward', 'here']);
  assert.deepEqual(pg.rowOf(C).querySelectorAll('button').map((b) => b.dataset.act), ['resume', 'back', 'forward', 'here']);
  assert.deepEqual(pg.rowOf(B).querySelectorAll('button'), [], 'nothing to send while nothing plays here');
  assert.equal(pg.rowOf(A).querySelector('[data-act=pause]').getAttribute('aria-label'), 'Pause: Living room TV');
  assert.equal(pg.asked.filter((x) => x.path === '/api/media/5').length, 1, 'one title read per film');
  assert.equal(pg.$('.screens-empty').hidden, true);
  pg.done();
});

test('the list refreshes every 4 s while the picker is open (a TV that starts later shows up) and stops when it closes', async () => {
  let tv = false;
  const pg = await page({ server: server(() => (tv ? [{ id: A, name: 'Living room TV', media: null, position: 0, paused: true, play: null }] : [])) });
  const opener = pg.$('.avatar-btn');
  pg.$('#menu-screens').click();
  await pg.tick(0);
  assert.equal(pg.$('.screens-empty').hidden, false, 'no other screen yet');
  assert.equal(pg.rows().length, 0);
  const n = pg.lists();
  tv = true;
  await pg.tick(4000);
  assert.equal(pg.lists(), n + 1);
  assert.equal(pg.rows().length, 1);
  assert.equal(pg.$('.screens-empty').hidden, true);
  pg.$('#screens-dialog').querySelector('.dialog-close').click();
  assert.equal(pg.$('#screens-dialog'), null, 'closed and gone');
  assert.equal(pg.doc.activeElement, opener, 'focus returns to the account button');
  await pg.tick(12000);
  assert.equal(pg.lists(), n + 1, 'nothing more is asked once closed');
  pg.done();
});

test('Play here pauses the other screen first and opens the film here at the exact paused position', async () => {
  const pg = await page({ server: server([{ id: A, name: 'Living room TV', media: 5, position: 754.5, paused: false, play: PLAY }],
    { pause: () => ({ ok: true, position: 760.25 }) }) });
  pg.$('#menu-screens').click();
  await pg.tick(0);
  pg.rowOf(A).querySelector('[data-act=here]').click();
  await pg.tick(0);
  const sent = pg.asked.find((x) => x.body?.action === 'pause');
  assert.deepEqual(sent.body, { action: 'pause', target: A, media: 5, play: PLAY, screen: SELF });
  assert.equal(pg.opened.length, 1);
  const [item, opener, , opts] = pg.opened[0];
  assert.equal(item.id, 5);
  assert.equal(opener, pg.$('.avatar-btn'));
  assert.deepEqual(opts, { at: 760.25 });
  assert.equal(pg.$('#screens-dialog'), null, 'the picker gives way to the player');
  pg.done();
});

test('Play here never plays twice: a pause the other screen declines opens nothing and says so', async () => {
  const pg = await page({ server: server([{ id: A, name: 'Living room TV', media: 5, position: 754.5, paused: false, play: PLAY }],
    { pause: () => fail(409) }) });
  pg.$('#menu-screens').click();
  await pg.tick(0);
  pg.rowOf(A).querySelector('[data-act=here]').click();
  await pg.tick(0);
  assert.equal(pg.opened.length, 0);
  assert.match(pg.$('#screens-status').textContent, /^Living room TV didn't take it/);
  assert.ok(pg.$('#screens-dialog').open, 'still open to try again');
  pg.done();
});

test('Pause, Resume and 10 s back or on reach the named play; the row, not a sentence, says what happened (#244)', async () => {
  const pg = await page({ server: server([{ id: A, name: 'Living room TV', media: 5, position: 754.5, paused: false, play: PLAY }],
    { back: () => ({ ok: true, position: 744.5 }) }) });
  pg.$('#menu-screens').click();
  await pg.tick(0);
  const back = pg.rowOf(A).querySelector('[data-act=back]');
  back.focus();
  back.click();
  await pg.tick(0);
  assert.deepEqual(pg.asked.find((x) => x.body?.action === 'back').body, { action: 'back', target: A, media: 5, play: PLAY, screen: SELF });
  assert.equal(pg.$('#screens-status').textContent, '', 'no "Back 10 seconds on…" line that could go stale against the row');
  assert.equal(pg.doc.activeElement?.dataset?.act, 'back', 'the keyboard stays on the same button after a redraw');
  pg.done();
});

test('Play there: this screen pauses, the film opens there at here(); an accepted open is not yet "playing"', async () => {
  const p = playerOf(7, { at: 47.25 });
  let there = null, paused = true;
  const pg = await page({ player: p, server: server(() => [{ id: B, name: 'Living room TV', media: there, position: 47.25, paused, play: there ? PLAY : null }],
    { open: () => { there = 7; return { ok: true, position: 47.25 }; } }) });
  pg.$('#player-dialog').showModal();
  pg.$('#player-screens').click();
  await pg.tick(0);
  assert.ok(pg.$('.player-frame').contains(pg.$('#screens-dialog')), 'over a film it opens in the player frame');
  assert.deepEqual(pg.rowOf(B).querySelectorAll('button').map((b) => b.dataset.act), ['open']);
  pg.rowOf(B).querySelector('[data-act=open]').click();
  await pg.tick(0);
  assert.deepEqual(pg.asked.find((x) => x.body?.action === 'open').body, { action: 'open', target: B, media: 7, position: 47.25, play: null, screen: SELF });
  assert.equal(p.el.paused, true, 'paused here');
  assert.equal(p.toggles, 1);
  assert.equal(pg.$('#player-dialog').open, false);
  assert.equal(pg.state.player, null);
  assert.ok(pg.$('#screens-dialog').open);
  // #244: the TV reports the film paused while it loads it. The row says Connecting… (no Resume to press on a film that
  // is starting) and no line repeats or contradicts it; "Tap Resume to start" stayed up after the TV played.
  assert.equal(now(pg, B), 'Connecting…');
  assert.equal(pg.rowOf(B).querySelectorAll('button').length, 0);
  assert.equal(pg.$('#screens-status').textContent, '');
  paused = false;
  await pg.tick(4000);
  assert.equal(now(pg, B), 'Playing · Film 7 · 0:47');
  assert.ok(pg.rowOf(B).querySelector('[data-act=pause]'));
  assert.equal(pg.$('#screens-status').textContent, '');
  pg.done();
});

const now = (pg, id) => pg.rowOf(id).querySelector('.screen-now').textContent;
async function handedOff(report) {
  const p = playerOf(7, { at: 47.25 });
  let there = null;
  const pg = await page({ player: p, server: server(() => [{ id: B, name: 'Living room TV', ...report(there) }],
    { open: () => { there = 7; return { ok: true, position: 47.25 }; } }) });
  pg.$('#player-dialog').showModal();
  pg.$('#player-screens').click();
  await pg.tick(0);
  pg.rowOf(B).querySelector('[data-act=open]').click();
  await pg.tick(0);
  return pg;
}

test('#244: the line never disagrees with the row: one state, from the TV\'s last report, through a whole hand-off', async () => {
  // The TV says paused (loading), then playing, then a person pauses it on the TV.
  const reports = [true, true, false, false, true, true, true, true, true];
  let i = 0;
  const pg = await handedOff((there) => ({ media: there, position: 47.25 + i, paused: there ? reports[Math.min(i, reports.length - 1)] : true,
    play: there ? PLAY : null }));
  const seen = [];
  for (; i < reports.length; i++) {
    const row = now(pg, B), line = pg.$('#screens-status').textContent;
    seen.push(row);
    assert.equal(line, '', `${i}: no sentence beside "${row}"`);
    await pg.tick(4000);
  }
  assert.deepEqual([...new Set(seen.map((x) => x.split(' · ')[0]))], ['Connecting…', 'Playing', 'Paused'],
    'a pause on the TV within the first 15 s reads Paused: only the first report is taken for loading');
  assert.ok(pg.rowOf(B).querySelector('[data-act=resume]'), 'paused on the TV: Resume');
  pg.done();
});

test('#244: a TV that keeps the film paused shows Paused and Resume after 15 s; one that never takes it gets the only line', async () => {
  let pg = await handedOff((there) => ({ media: there, position: 47.25, paused: true, play: there ? PLAY : null }));
  await pg.tick(12000);
  assert.equal(now(pg, B), 'Connecting…');
  await pg.tick(4000);
  assert.equal(now(pg, B), 'Paused · Film 7 · 0:47');
  assert.ok(pg.rowOf(B).querySelector('[data-act=resume]'));
  assert.equal(pg.$('#screens-status').textContent, '');
  pg.done();

  pg = await handedOff(() => ({ media: null, position: 0, paused: true, play: null }));
  assert.equal(now(pg, B), 'Connecting…');
  await pg.tick(16000);
  assert.equal(now(pg, B), 'Ready to play');
  assert.equal(pg.$('#screens-status').textContent, "Living room TV hasn't started it.");
  pg.done();
});

// Round 1 review (desk): the hand-off's 15 s ran only on a good list, so a list that kept failing left Connecting… with no
// buttons at 24 s; and a TV that started at 20 s showed Playing beside "hasn't started it".
test('#244 r1: a list that keeps failing never leaves Connecting… up; the failure is said and the next good list clears it', async () => {
  let down = false, took = true;
  const pg = await handedOff((there) => {
    if (down) throw fail(0);
    return { media: took ? there : null, position: 47.25, paused: true, play: took && there ? PLAY : null };
  });
  assert.equal(now(pg, B), 'Connecting…');
  down = true;
  await pg.tick(4000);
  assert.equal(pg.$('#screens-status').textContent, "Can't reach Static right now.", 'a failed list says so, rows or not');
  await pg.tick(12000);
  assert.equal(now(pg, B), 'Paused · Film 7 · 0:47', 'at 16 s: the last report, not Connecting…');
  assert.ok(pg.rowOf(B).querySelector('[data-act=resume]'));
  await pg.tick(8000);
  assert.equal(now(pg, B), 'Paused · Film 7 · 0:47', 'still at 24 s');
  assert.equal(pg.$('#screens-status').textContent, "Can't reach Static right now.");
  down = false;
  await pg.tick(4000);
  assert.equal(pg.$('#screens-status').textContent, '', 'the next good list clears it');
  pg.done();

  // the TV never took it and the list is down at 15 s: the failure stays the line, not a guess that it never started
  took = false; down = false;
  const pg2 = await handedOff((there) => {
    if (down) throw fail(0);
    return { media: took ? there : null, position: 0, paused: true, play: null };
  });
  down = true;
  await pg2.tick(16000);
  assert.equal(now(pg2, B), 'Ready to play');
  assert.equal(pg2.$('#screens-status').textContent, "Can't reach Static right now.");
  pg2.done();
});

test('#244 r1: a TV that starts after the 15 s line clears it: never Playing beside "hasn\'t started it"', async () => {
  let took = false;
  const pg = await handedOff(() => ({ media: took ? 7 : null, position: 47.25, paused: !took, play: took ? PLAY : null }));
  await pg.tick(16000);
  assert.equal(pg.$('#screens-status').textContent, "Living room TV hasn't started it.");
  took = true;
  await pg.tick(4000);
  assert.equal(now(pg, B), 'Playing · Film 7 · 0:47', 'at 20 s it reports playing');
  assert.equal(pg.$('#screens-status').textContent, '', 'and the line goes with it');
  pg.done();
});

test('A missing acknowledgement never restarts the sender', async () => {
  const p = playerOf(7);
  const pg = await page({ player: p, server: server([{ id: B, name: 'Living room TV', media: null, position: 0, paused: true, play: null }],
    { open: () => fail(504) }) });
  pg.$('#player-dialog').showModal();
  pg.$('#player-screens').click();
  await pg.tick(0);
  pg.rowOf(B).querySelector('[data-act=open]').click();
  await pg.tick(0);
  assert.equal(p.el.paused, true, 'the TV may already be playing');
  assert.equal(p.toggles, 1);
  assert.equal(pg.$('#screens-status').textContent, "Living room TV didn't answer. Try again. Paused here.");
  pg.done();
});

test('a switch or sign-out while the picker is open closes it; an answer after the person closed it is a toast', async () => {
  let release;
  const pg = await page({ server: server([{ id: A, name: 'Living room TV', media: 5, position: 10, paused: false, play: PLAY }],
    { pause: () => new Promise((r) => { release = r; }) }) });
  pg.$('#menu-screens').click();
  await pg.tick(0);
  pg.rowOf(A).querySelector('[data-act=pause]').click();
  await pg.tick(0);
  const busy = pg.rowOf(A).querySelector('[data-act=pause]');
  assert.equal(busy.getAttribute('aria-disabled'), 'true', 'busy, yet still focusable for the keyboard');
  busy.click();
  await pg.tick(0);
  assert.equal(pg.asked.filter((x) => x.body?.action === 'pause').length, 1, 'one ask at a time per screen');
  pg.$('#screens-dialog').close();
  release(fail(409));
  await pg.tick(0);
  assert.equal(pg.toasts.length, 1);
  assert.match(pg.toasts[0][0], /^Living room TV didn't take it/);
  assert.equal(pg.toasts[0][1], 'error');

  pg.$('#menu-screens').click();
  await pg.tick(0);
  assert.ok(pg.$('#screens-dialog'));
  const n = pg.lists();
  pg.state.generation = 2;
  await pg.tick(4000);
  assert.equal(pg.$('#screens-dialog'), null, 'closed for the new session');
  assert.equal(pg.lists(), n, 'and nothing asked for it');
  pg.done();
});

test('the adapter: idle only signed in with no film and nothing modal; the player is paused and moved as the player does', async () => {
  const pg = await page({ server: server([]) });
  const a = pg.adapter();
  assert.equal(a.tv, false);
  assert.equal(a.idle(), true);
  assert.equal(a.player(), null);
  pg.$('#player-dialog').showModal();
  assert.equal(a.idle(), false, 'a dialog is open');
  pg.$('#player-dialog').close();
  pg.state.csrf = null;
  assert.equal(a.idle(), false, 'signed out');
  pg.state.csrf = 'csrf';

  const p = playerOf(7, { at: 120 });
  pg.state.player = p;
  assert.equal(a.idle(), false, 'a film is open');
  const now = a.player();
  assert.equal(now.media, 7);
  assert.equal(now.now(), 120);
  assert.equal(now.paused, false);
  assert.equal(now.s, p, 'the instance, so a command for the film before never reaches the next');
  now.pauseIt();
  now.pauseIt();
  assert.equal(p.toggles, 1, 'pause never toggles a paused film back on');
  const resumed = a.player().playIt();
  await pg.tick(1000);
  assert.equal(await resumed, true);
  a.player().seekTo(130);
  assert.deepEqual(p.seeks, [130]);

  // A play the browser refuses (autoplay) is no resume.
  const q = playerOf(8, { paused: true, blocked: true });
  pg.state.player = q;
  const refused = a.player().playIt();
  await pg.tick(1000);
  assert.equal(await refused, false);

  // An open from another screen: the film from where it was there, through openPlayer; the idle screen hears a press.
  pg.state.player = null;
  pg.doc.body.append(pg.doc.createElement('div'));
  pg.doc.body.children.at(-1).className = 'idle';
  a.open({ media: film(5), startAt: 47.25 });
  assert.deepEqual(pg.events, ['pointerdown']);
  assert.deepEqual(pg.opened.at(-1), [film(5), null, null, { at: 47.25 }]);
  pg.done();
});

test('A seek cannot restart the sender or launch two receivers while transferring', async () => {
  let answer, onPlay;
  const p = playerOf();
  p.toggle = () => {}; // the seek swallowed it
  p.el.pause = () => { p.el.paused = true; };
  p.el.addEventListener = (_, fn) => { onPlay = fn; };
  p.el.removeEventListener = (_, fn) => { if (fn === onPlay) onPlay = null; };
  const pg = await page({player: p, server: server([A, B].map(id => ({id, name: 'TV', media: null})),
    {open: () => new Promise(resolve => { answer = resolve; })})});
  pg.$('#player-dialog').showModal();
  pg.$('#player-screens').click();
  await pg.tick(0);
  pg.rowOf(A).querySelector('button').click();
  pg.rowOf(B).querySelector('button').click();
  assert.equal(p.el.paused, true);
  p.el.paused = false;
  onPlay();
  assert.equal(p.el.paused, true);
  assert.equal(pg.asked.filter(x => x.body?.action === 'open').length, 1);
  answer({ok: true});
  await pg.tick(0);
  assert.equal(onPlay, null);
  assert.equal(pg.state.player, null);
  pg.done();
});

test('A pending refill gets cancelled even if the video is already paused', async () => {
  const p = playerOf(7, {paused: true});
  let waiting = true;
  p.pause = () => { waiting = false; };
  const pg = await page({player: p, server: server([])});
  assert.equal(pg.adapter().player().pauseIt(), true);
  assert.equal(waiting, false);
  assert.equal(p.toggles, 0);
  pg.done();
});

// ---- #245: one tap to the person's own TV here (docs/SCREENS-CLIENT.md, "Send to your TV") ------------------------
// The title sheet's row ends in a chip naming the TV. app.js asks chip() once per sheet, before the row is drawn, and
// ready() each time Play knows its copy; the chip keeps its place, unseen, until then. The server says which screens
// are a TV at the same place as this phone ("near", "tv"); anything else gets no chip.
const TV = { id: A, name: 'Living room TV', media: null, position: 0, paused: true, play: null, tv: true, near: true };
function sheetRow(pg, chip) {
  const hint = pg.doc.createElement('p');
  hint.className = 'play-hint'; hint.hidden = true;
  const row = pg.doc.createElement('div');
  row.className = 'hero-actions';
  if (chip) row.append(chip);
  const head = pg.doc.createElement('div');
  head.className = 'title-headline';
  head.append(row, hint);
  pg.doc.body.append(head);
  return hint;
}

test('#245 nearby only: a TV here gets a chip; away, a TV elsewhere, a busy TV or a phone get none', async () => {
  const here = await page({ server: server([TV, { ...TV, id: B, name: 'iPhone · Safari', tv: false }]) });
  const b = here.state.sendChip.chip();
  assert.ok(b, 'a TV at the same place: a chip');
  assert.equal(b.querySelector('.send-name').textContent, 'Living room TV', 'just the TV\'s name');
  assert.equal(b.getAttribute('aria-label'), 'Play on Living room TV');
  assert.equal(b.getAttribute('type'), 'button');
  assert.ok(b.classList.contains('is-off'), 'unseen until Play knows a copy');
  assert.ok(b.querySelector('svg.icon'), 'the icon does the work');
  here.done();
  for (const [why, screens] of [
    ['away (not at the same place)', [{ ...TV, near: false }]],
    ['a place the server can\'t tell', [{ ...TV, near: undefined }]],
    ['the TV is busy playing', [{ ...TV, media: 5, play: PLAY }]],
    ['only a phone here', [{ ...TV, tv: false }]],
    ['no screens', []],
  ]) {
    const pg = await page({ server: server(screens) });
    assert.equal(pg.state.sendChip.chip(), null, why);
    pg.done();
  }
});

test('#245 nothing moves: an answer after the sheet is drawn adds no chip to it; it counts for the next sheet', async () => {
  let held = true, release;
  const gate = new Promise((r) => { release = r; });
  const base = server([TV]);
  const pg = await page({ server: async (p, b) => { if (b.action === 'list' && held) await gate; return base(p, b); } });
  assert.equal(pg.state.sendChip.chip(), null, 'no answer yet: this sheet has no chip');
  held = false; release();
  await pg.tick(0);
  assert.ok(pg.state.sendChip.chip(), 'the next sheet has it');
  await pg.tick(300_001);
  assert.equal(pg.state.sendChip.chip(), null, 'an answer older than 5 minutes stands for nothing');
  const before = pg.lists();
  pg.doc.fire('pointerdown');
  await pg.tick(0);
  assert.equal(pg.lists(), before + 1, 'a press anywhere reads the list again');
  pg.doc.fire('pointerdown');
  await pg.tick(0);
  assert.equal(pg.lists(), before + 1, 'at most once in 15 s');
  assert.ok(pg.state.sendChip.chip());
  pg.state.username = 'someone-else';
  assert.equal(pg.state.sendChip.chip(), null, 'another person on this page: nothing from the last one');
  pg.done();
});

test('#245 tap: the ring is the wait, words only after 3 s, then the remote opens connected to that TV', async () => {
  let answer;
  const pg = await page({ server: server([TV], { open: (body) => new Promise((r) => { answer = () => r({ ok: true, position: body.position }); }) }) });
  const b = pg.state.sendChip.chip();
  const hint = sheetRow(pg, b);
  b.click();
  await pg.tick(0);
  assert.equal(pg.asked.filter((x) => x.body?.action === 'open').length, 0, 'unseen (no copy yet): a tap does nothing');
  pg.state.sendChip.ready(b, { media: 9, at: 754.5 });
  assert.equal(b.classList.contains('is-off'), false, 'Play has a copy: the chip shows');
  b.focus();
  assert.equal(pg.doc.activeElement, b, 'reachable by keys');
  b.click();
  await pg.tick(0);
  const open = pg.asked.filter((x) => x.body?.action === 'open');
  assert.equal(open.length, 1);
  assert.deepEqual({ ...open[0].body, screen: undefined }, { action: 'open', target: A, media: 9, position: 754.5, play: null, screen: undefined });
  assert.equal(b.getAttribute('aria-busy'), 'true');
  assert.ok(b.querySelector('.btn-spinner'), 'the ring in the chip');
  assert.equal(b.querySelector('.send-name').textContent, 'Living room TV', 'the name stays: the chip keeps its size');
  b.click();
  await pg.tick(0);
  assert.equal(pg.asked.filter((x) => x.body?.action === 'open').length, 1, 'a second tap while it waits sends nothing');
  await pg.tick(2900);
  assert.equal(hint.hidden, true, 'no words before 3 s');
  await pg.tick(100);
  assert.equal(hint.hidden, false);
  assert.equal(hint.textContent, 'Connecting to Living room TV…');
  answer();
  await pg.tick(0);
  assert.equal(hint.hidden, true, 'the words go');
  assert.equal(b.getAttribute('aria-busy'), null);
  assert.ok(b.querySelector('svg.icon') && !b.querySelector('.btn-spinner'), 'the icon is back');
  const dlg = pg.$('#screens-dialog');
  assert.ok(dlg?.open, 'the remote for that TV opens');
  await pg.tick(0);
  assert.match(dlg.textContent, /Living room TV/);
  dlg.close();
  pg.done();
});

test('#245 busy at the tap: the 409 is the last word, said in the same quiet line; the chip comes back', async () => {
  for (const [why, open] of [['409 busy', () => fail(409)], ['declined (ok false)', () => ({ ok: false })]]) {
    const pg = await page({ server: server([TV], { open }) });
    const b = pg.state.sendChip.chip();
    const hint = sheetRow(pg, b);
    pg.state.sendChip.ready(b, { media: 9, at: 0 });
    b.click();
    await pg.tick(0);
    assert.equal(hint.hidden, false, why);
    assert.equal(hint.textContent, screensModule.said(fail(409), 'Living room TV'), why);
    assert.equal(b.getAttribute('aria-busy'), null);
    assert.equal(pg.$('#screens-dialog'), null, 'no remote for a TV that said no');
    assert.equal(pg.toasts.length, 0, 'no toast: the line under the row says it');
    await pg.tick(5000);
    assert.equal(hint.textContent, screensModule.said(fail(409), 'Living room TV'), 'no late "Connecting" over the answer');
    pg.done();
  }
});

test('#245 two TVs here: the one this phone sent to last, else the first by name', async () => {
  const store = new Map();
  globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) };
  try {
    const pg = await page({ server: server([{ ...TV, id: B, name: 'Bedroom TV' }, TV]) });
    const first = pg.state.sendChip.chip();
    assert.equal(first.querySelector('.send-name').textContent, 'Bedroom TV');
    store.set('static.sendTo', 'Living room TV');
    assert.equal(pg.state.sendChip.chip().querySelector('.send-name').textContent, 'Living room TV');
    pg.done();
  } finally { delete globalThis.localStorage; }
});
