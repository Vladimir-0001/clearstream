// #1127 title pass (docs/UI.md): an owned film's waiting Play keeps Find another copy's place from the first draw, so
// the library's answer doesn't push the row around. renderPrimary runs in a vm on tests/d16_web2.cjs's small DOM and
// helpers (copied here so each file stands alone). Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/title_pass_primary.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// D16_APP: another app.js to run these against (the code before #1127, to see them fail there).
const SOURCE = fs.readFileSync(process.env.D16_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};

// A small DOM: compound selectors (tag, .class, [attr], [attr="v"], [attr=v]), parents, dataset, select values, focus.
function dom() {
  const document = { activeElement: null, body: null, createElement: () => ({ canPlayType: () => '' }) };
  const parse = (sel) => {
    const tag = /^[a-z]+/.exec(sel)?.[0] ?? null;
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map((m) => m[1]);
    const attrs = [...sel.matchAll(/\[([\w-]+)(?:="([^"]*)"|=([^\]]*))?\]/g)].map((m) => [m[1], m[2] ?? m[3]]);
    const not = /:not\(\[disabled\]\)/.test(sel);
    return (n) => (!tag || n.tag === tag) && classes.every((c) => n.classes().includes(c))
      && attrs.every(([k, v]) => (v === undefined ? k in n.attrs : String(n.attrs[k]) === v)) && (!not || !n.disabled);
  };
  const kebab = (k) => k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);
  class El {
    constructor(tag, attrs = {}, kids = []) {
      this.tag = tag; this.attrs = {}; this.listeners = {}; this.parent = null; this.kids = []; this.style = {};
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      for (const [k, v] of Object.entries(attrs ?? {})) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'dataset') Object.assign(this.dataset, v);
        else if (k.startsWith('on')) this.addEventListener(k.slice(2), v);
        else this.attrs[k] = v === true ? '' : String(v);
      }
      this.append(...kids);
    }
    classes() { return String(this.attrs.class ?? '').split(/\s+/).filter(Boolean); }
    get hidden() { return 'hidden' in this.attrs; }
    set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get disabled() { return 'disabled' in this.attrs; }
    set disabled(v) { if (v) this.attrs.disabled = ''; else delete this.attrs.disabled; }
    get dataset() {
      const el = this;
      return new Proxy({}, {
        get: (_, k) => el.attrs[`data-${kebab(String(k))}`],
        set: (_, k, v) => { el.attrs[`data-${kebab(String(k))}`] = String(v); return true; },
      });
    }
    get value() { return this.tag === 'select' ? this.attrs.value ?? this.children[0]?.attrs.value ?? '' : this.attrs.value ?? ''; }
    set value(v) { this.attrs.value = String(v); }
    get selectedOptions() { return this.children.filter((o) => o.attrs.value === this.value); }
    get children() { return this.kids.filter((k) => k instanceof El); }
    get childNodes() { return [...this.kids]; } // round 11: the sheet's one main button takes a redraw's words from them
    get textContent() { return this.kids.map((k) => (k instanceof El ? k.textContent : String(k))).join(''); }
    set textContent(v) { this.replaceChildren(...(v === '' || v == null ? [] : [String(v)])); }
    get isConnected() { return this.root || !!this.parent?.isConnected; }
    append(...kids) {
      for (const k of kids.flat()) {
        if (k === null || k === undefined || k === false) continue;
        if (k instanceof El) { k.parent?.kids.splice(k.parent.kids.indexOf(k), 1); k.parent = this; }
        this.kids.push(k instanceof El ? k : String(k));
      }
    }
    replaceChildren(...kids) { for (const k of this.kids) if (k instanceof El) k.parent = null; this.kids = []; this.append(...kids); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
    removeEventListener(name, fn) { this.listeners[name] = (this.listeners[name] ?? []).filter((f) => f !== fn); }
    click() { for (const fn of this.listeners.click ?? []) fn({ target: this, preventDefault() {} }); }
    all(sel, test = parse(sel), out = []) { for (const k of this.children) { if (test(k)) out.push(k); k.all(sel, test, out); } return out; }
    querySelector(sel) { return this.all(sel)[0] ?? null; }
    querySelectorAll(sel) { return this.all(sel); }
    matches(sel) { return parse(sel)(this); }
    closest(sel) { const test = parse(sel); let n = this; while (n && !test(n)) n = n.parent; return n ?? null; }
    contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
    focus() { document.activeElement = this; }
    scrollIntoView() {}
  }
  const h = (tag, attrs, ...kids) => new El(tag, attrs, kids);
  return { document, El, h };
}

const copy = (id, s, e, position = 0, played_at = 0) => ({ media: { id, title: `Show.S0${s}E0${e}.mkv`, browser_playable: true, size: 1 },
  season: s, episodes: [e], position, duration: 2700, played_at, hidden: false });
const ep = (n) => ({ season: 1, episode: n, title: ['One', 'Two', 'Three'][n - 1], released: `2020-01-0${n}` });
const SHOW = { kind: 'series', id: 'tt9001', title: 'Sandbox Show', episodes: [ep(1), ep(2), ep(3)] };

// The shared helpers both D pages need: the real localFor, playButton, primaryTarget, the health words.
const commonScript = () => `const responses = new Map(); const HEALTH_URL = "/api/health";
    ${between('const epShort = ', '\n')}
    ${between('function fmtClock(', 'function sheetFor(')}
    ${between('function localFor(', '// "Resume" / "Stopped at"')}
    ${between('function episodeView(', 'const rightsKey = ')}
    ${between('const RESUME_FROM = ', '\n')}
    ${between('function isResumable(', '// An episode row\'s watch state')}
    ${between('function resumeLeft(', '// Hiding keeps the resume point')}
    ${between('function episodeSeen(', 'function playButton(')}
    ${between('function playButton(', '// A slow action says so')}
    ${between('function primaryTarget(', '// The aired episode after')}
    ${between('function healthProblem(', 'const warmedPlayback')}`;

// renderPrimary in a vm, as tests/d16_web.cjs's sheetPage runs it.
function primary({ title, local, health, unfinished, wait = '', owned, pending = false, extra = {} }) {
  const { document, El, h } = dom();
  const chooser = [];
  const content = new El('div');
  content.root = true;
  const ctx = vm.createContext({
    URLSearchParams, Promise, Map, Set, console: { warn() {}, log() {} },
    api: async (url) => (url.startsWith('/api/playback/') ? { position: 0, duration: 0, updated_at: 0 } : {}),
    cachedApi: async () => title, h, icon: () => h('svg'), document, $: () => new El('div'),
    navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test' }, greedyWanted: () => false, ensureHls: () => Promise.resolve(), hevcParam: () => '',
    preloadPlayerEngine() {}, // day 29: warmPlayback's script head start is this one call now
    getUnavailable: () => null, GET_WAIT: 'Plays while it downloads.', getWait: () => wait, openChooser: (target) => chooser.push(target && { ...target }), renderEpisodes() {}, lateEpisodes() {},
    whenFree: (draw) => draw(), // day 48: no press in progress here
    prepareTitle: () => Promise.resolve(), openPlayer() {}, pressing() {}, pressPlay() {}, toast() {}, requestAnimationFrame() {},
    // Home's "In library" marks, already in when the sheet opens (the waiting Play's words and its kept neighbours)
    ownedTitles: Object.assign(async () => new Set(owned ?? []), { last: owned && new Set(owned) }),
  });
  vm.runInContext(`${commonScript()}
    let sessionGeneration = 0; const warmed = new Map(); const warmedPlayback = new Map();
    const state = { admin: false, titleSeq: 0 };
    ${between('const savedKey = ', '// Public release searches are expensive')}
    ${between('const DAY_FORMAT = ', '\n}\n')}\n}
    ${between('const warmStarts = new Map();', '// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Copy again for Apple")')}
    function page(title, sheet, isSeries, detailsPending, primarySlot, playHint, content, main, section) {
      ${between('\n  main.append(section);\n', '  // A damaged copy says so where it is offered')}
      return renderPrimary;
    }
    this.page = page; this.state = state; this.responses = responses; this.HEALTH_URL = HEALTH_URL;`, ctx);
  if (health) ctx.responses.set(ctx.HEALTH_URL, { data: { items: health }, at: Date.now() });
  const slot = h('span', { class: 'primary-slot' });
  const hint = h('p', { class: 'play-hint', role: 'status', hidden: true });
  content.append(slot, hint);
  const avail = { local, downloads: [], partial: false, unfinished, ...extra };
  const sheet = { key: `${title.kind}/${title.id}`, title, avail: pending ? null : avail, failed: false, listeners: new Set(), tracked: new Set() };
  ctx.state.sheet = sheet;
  const renderPrimary = ctx.page(title, sheet, title.kind === 'series', false, slot, hint, content, { append() {} }, null);
  renderPrimary();
  return {
    chooser,
    buttons: () => slot.children.map((b) => b.querySelector('span')?.textContent ?? b.textContent),
    hint: () => (hint.hidden ? '' : hint.textContent),
    hintTitle: () => hint.title ?? '',
    replace: () => slot.querySelector('[data-row="replace"]'),
    answer: () => { sheet.avail = avail; renderPrimary(); }, // the library's answer lands
  };
}

// The title pass (after #1099's TV chip): Find another copy holds its place from the first draw, so the answer
// doesn't push the row around. Hidden and inert while Play waits; the answer shows that same node.
test('title pass: an owned film\'s waiting Play keeps Find another copy\'s place, and the answer shows that same node', () => {
  const film = { kind: 'movie', id: 'tt9003', title: 'Sandbox Film', episodes: [] };
  const local = [{ ...copy(8, 0, 0), season: null, episodes: [] }];
  const f = primary({ title: film, local, owned: ['movie/tt9003'], pending: true });
  assert.deepEqual(f.buttons(), ['Play', 'Find another copy'], 'before: Play alone, the neighbour came with the answer');
  const kept = f.replace();
  assert.equal(kept.getAttribute('aria-hidden'), 'true', 'hidden from screen readers while Play waits');
  assert.equal(kept.disabled, true, 'not pressable while Play waits');
  kept.click();
  assert.deepEqual(f.chooser, [], 'a press on the hidden place opens nothing');
  f.answer();
  assert.deepEqual(f.buttons(), ['Play', 'Find another copy']);
  assert.equal(f.replace(), kept, 'the same node, not a new one beside Play');
  assert.equal(kept.getAttribute('aria-hidden'), null);
  assert.equal(kept.disabled, false);
  kept.click();
  assert.deepEqual(f.chooser, [null], 'the film\'s chooser');
});

test('title pass guards: no kept place for a film not in the library, a show, or a wrong guess (a free copy)', () => {
  const film = { kind: 'movie', id: 'tt9004', title: 'Sandbox Film', episodes: [] };
  const local = [{ ...copy(9, 0, 0), season: null, episodes: [] }];
  assert.deepEqual(primary({ title: film, local, owned: [], pending: true }).buttons(), ['Get & play']);
  assert.deepEqual(primary({ title: SHOW, local: [copy(31, 1, 1)], owned: ['series/tt9001'], pending: true }).buttons(), ['Play']);
  const free = primary({ title: film, local, owned: ['movie/tt9004'], pending: true, extra: { free: { state: 'ready' } } });
  free.answer();
  assert.deepEqual(free.buttons(), ['Play'], 'the guess was wrong: the place goes');
});
