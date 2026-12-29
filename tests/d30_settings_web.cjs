'use strict';
// Day 30: Settings' "Language & subtitles" card, its subtitle look, the page's index and Library health's disclosure
// (docs/UI.md "Day 30: Settings, one language").
// D30_APP / D30_CSS / D30_SETTINGS run the same tests against another source (the base, for fail-before).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(process.env.D30_APP || 'app/static/app.js', 'utf8');
const css = fs.readFileSync(process.env.D30_CSS || 'app/static/styles.css', 'utf8');
const part = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)));
// Day 37 lean: Settings' page is system.js's (app.js's loadSystem imports it with the status and settings.js).
const system = fs.readFileSync(process.env.D30_SYSTEM || 'app/static/system.js', 'utf8');
const settingsFile = process.env.D30_SETTINGS || path.resolve('app/static/settings.js');

// A small DOM: elements, simple selectors (tag, .class, [attr], :checked, comma lists, descendant "a b").
class El {
  constructor(tag) { this.tag = tag; this.nodeType = 1; this.attrs = {}; this.nodes = []; this.listeners = {}; this.parent = null; this.dataset = {}; this.checked = false; this.disabled = false; this.value = ''; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'checked') this.checked = true;
    if (k === 'value') this.value = String(v);
    if (k.startsWith('data-')) this.dataset[k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = String(v);
  }
  getAttribute(k) { return this.attrs[k] ?? null; }
  set className(v) { this.attrs.class = v; }
  get className() { return this.attrs.class ?? ''; }
  get classList() { return { add: (c) => { this.attrs.class = `${this.className} ${c}`.trim(); }, remove: (c) => { this.attrs.class = this.className.split(' ').filter((x) => x !== c).join(' '); }, contains: (c) => this.className.split(' ').includes(c) }; }
  get textContent() { return this.nodes.map((n) => (typeof n === 'string' ? n : n.textContent)).join(''); }
  set textContent(v) { this.nodes = [String(v)]; }
  append(...cs) { for (const c of cs) if (c != null) { if (typeof c !== 'string') c.parent = this; this.nodes.push(c); } }
  prepend(...cs) { const rest = this.nodes; this.nodes = []; this.append(...cs); this.nodes.push(...rest); }
  replaceChildren(...cs) { this.nodes = []; this.append(...cs); }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  fire(type) { let el = this; while (el) { for (const fn of el.listeners[type] ?? []) fn({ target: this }); el = el.parent; } }
  click() { if (this.tag === 'input') { for (const r of this.root().querySelectorAll(`input[name="${this.attrs.name}"]`)) r.checked = false; this.checked = true; this.fire('change'); } else this.fire('click'); }
  root() { let el = this; while (el.parent) el = el.parent; return el; }
  get isConnected() { return this.root() === document.body; }
  replaceWith() {} // a card that couldn't load takes itself away
  remove() {}
  get children() { return this.nodes.filter((n) => typeof n !== 'string'); }
  get all() { return this.children.flatMap((n) => [n, ...n.all]); }
  scrollIntoView() { scrolled.push(this); }
  focus() { focused.push(this); }
  matches(sel) {
    return sel.split(',').some((one) => {
      const chain = one.trim().split(/\s+/);
      const simple = (el, s) => {
        const m = s.match(/^([a-z0-9]*)(?:#([\w-]+))?((?:\.[\w-]+)*)((?:\[[^\]]+\])*)(:checked)?$/);
        if (!m) throw new Error(`selector ${s}`);
        const [, tag, id, classes, attrs, checked] = m;
        if (tag && el.tag !== tag) return false;
        if (id && el.attrs.id !== id) return false;
        if (classes && !classes.slice(1).split('.').every((c) => el.className.split(' ').includes(c))) return false;
        for (const [, k, v] of attrs.matchAll(/\[([\w-]+)(?:="?([^"\]]*)"?)?\]/g)) if (v == null ? !(k in el.attrs) : el.attrs[k] !== v) return false;
        return !checked || el.checked;
      };
      if (!simple(this, chain.at(-1))) return false;
      let el = this.parent;
      for (let i = chain.length - 2; i >= 0; i--) { while (el && !simple(el, chain[i])) el = el.parent; if (!el) return false; el = el.parent; }
      return true;
    });
  }
  querySelectorAll(sel) { return this.all.filter((n) => n.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] ?? null; }
}
const scrolled = [], focused = [];
const document = { createElement: (tag) => new El(tag), body: new El('body'), documentElement: new El('html') };
globalThis.document = document;
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c);
  return el;
}
const panel = (_icon, title, ...children) => h('section', { class: 'panel' }, h('h3', { class: 'panel-title' }, title), ...children);
const tick = () => new Promise((r) => setTimeout(r, 0));

test('Language & subtitles: one select, the line saying what it changes, and the look kept with the language', async () => {
  const { language } = await import(settingsFile);
  const calls = [], toasts = [];
  const state = { language: 'en', languages: ['en', 'fr'], subtitleLook: 'l-box' };
  let fail = false;
  const busy = []; // the desk's review of #354: every control is off while a change is on its way (one at a time)
  const api = async (p, opts) => {
    calls.push([p, opts.method, opts.json]);
    busy.push([document.body.querySelector('#account-language'), ...document.body.querySelectorAll('.sub-look input')].every((el) => el.disabled));
    if (fail) throw new Error('No connection');
    return { language: opts.json.language ?? state.language, subtitle_look: opts.json.subtitle_look ?? state.subtitleLook };
  };
  const setIdentity = (s) => { state.language = s.language; state.subtitleLook = document.documentElement.dataset.sub = s.subtitle_look || ''; };
  const card = language({ h, api, panel, toast: (m) => toasts.push(m), state, setIdentity, languageName: (c) => ({ en: 'English', fr: 'French' })[c] });
  document.body.replaceChildren(card);
  assert.equal(card.querySelector('.panel-title').textContent, 'Language & subtitles');
  assert.match(card.textContent, /Films, shows and subtitles in/);
  assert.match(card.textContent, /Audio and subtitles start in this language when a copy has it\. You can still change them while watching\./);
  assert.deepEqual(card.querySelectorAll('input:checked').map((r) => r.value), ['l', 'box'], 'the account\'s look, checked');
  assert.ok(card.querySelector('.sub-preview .player-subs'), 'the preview is the player\'s own words (styles.css)');

  const select = card.querySelector('#account-language');
  select.value = 'fr';
  select.fire('change');
  await tick();
  assert.deepEqual(calls.at(-1), ['/api/auth/language', 'PUT', { language: 'fr' }]);

  card.querySelectorAll('input').find((r) => r.value === 's').click();
  assert.equal(document.documentElement.dataset.sub, 's-box', 'the preview changes at once');
  await tick();
  assert.deepEqual(calls.at(-1), ['/api/auth/language', 'PUT', { subtitle_look: 's-box' }], 'a look alone sends no language');
  assert.equal(state.subtitleLook, 's-box');
  assert.equal(state.language, 'fr');
  assert.deepEqual(busy, [true, true], 'the select and the look were off during both sends');
  assert.ok(![select, ...card.querySelectorAll('input')].some((el) => el.disabled), 'and on again after');

  fail = true;
  card.querySelectorAll('input').find((r) => r.value === 'none').click();
  await tick();
  assert.equal(document.documentElement.dataset.sub, 's-box', 'a refused change goes back');
  assert.deepEqual(card.querySelectorAll('input:checked').map((r) => r.value), ['s', 'box']);
  assert.deepEqual(toasts, ['No connection']);
});

test('the index names every card, a member\'s and the administrator\'s (one still loading), one press each', async () => {
  const { index } = await import(settingsFile);
  const group = (title, ...cards) => h('section', { class: 'settings-group' }, h('h2', { class: 'settings-group-title' }, title), h('div', { class: 'cards' }, ...cards));
  const root = h('div', { id: 'system-cards' },
    group('Your account', panel('x', 'Language & subtitles'), panel('x', 'Player')),
    group('Server', panel('x', 'Library health'), h('div', { class: 'panel sk', 'data-title': 'Connectors' })),
    group('About', panel('x', 'Static')));
  document.body.replaceChildren(root);
  index(h, root);
  const nav = root.querySelector('nav.settings-index');
  assert.equal(root.children[0], nav, 'first: beside the cards on a desktop, above them on a phone');
  assert.ok(root.classList.contains('has-index'));
  assert.deepEqual(nav.querySelectorAll('p').map((p) => p.textContent), ['Your account', 'Server', 'About']);
  const buttons = nav.querySelectorAll('button');
  assert.deepEqual(buttons.map((b) => b.textContent), ['Language & subtitles', 'Player', 'Library health', 'Connectors', 'Static']);
  buttons[2].fire('click');
  const health = root.querySelectorAll('.panel-title').find((t) => t.textContent === 'Library health');
  assert.equal(scrolled.at(-1), health, 'one press: the card\'s heading in view');
  assert.equal(focused.at(-1), health, 'and the focus with it');
  assert.equal(health.tabIndex, -1);
});

test('Settings draws the card first under Your account, with the index, from settings.js (asked with the status)', () => {
  assert.match(part('async function loadSystem()', '// ---------- link a TV'),
    /new URL\("\/static\/system\.js", location\.href\)[\s\S]*await Promise\.all\(\[api\("\/api\/system\/status"\), import\("\/static\/settings\.js"\)\.catch\(\(\) => \(\{\}\)\),\s+import\(url\.href\)/);
  const settings = system;
  assert.match(settings, /settingsGroup\("Your account", m\.language\?\.\(/);
  assert.match(settings, /m\.index\?\.\(h, root\);/);
  assert.doesNotMatch(settings, /Your language/, 'no longer inside "Ready before you press Play"');
});

test('card titles are h3 under their group\'s h2', () => {
  assert.match(part('function panel(', '\n}\n'), /h\("h3", \{ class: "panel-title" \}/);
});

test('Library health: the rows behind one disclosure, the same element across redraws', () => {
  const settings = system;
  assert.match(settings, /healthMore = h\("details", \{\}\)/);
  assert.match(settings, /healthMore\.replaceChildren\(h\("summary", \{\}, `Files to look at \(\$\{n\}\)`\), \.\.\.rows, \.\.\.subRows\);/);
  assert.match(settings, /healthBox\.replaceChildren\(summaryLine, healthDone, n \? healthMore : "",/);
});

// tests/test_moved_files.py has the server's side: index.forget_places.
test('"Forget them" says how many of the files have someone\'s place before it asks', async () => {
  const { health } = await import(settingsFile);
  const asked = [], sent = [];
  globalThis.confirm = (words) => { asked.push(words); return false; };
  const press = (forget, forget_places) => {
    const cards = health({ h, panel, toast() {}, api: (...a) => { sent.push(a); return Promise.resolve({}); } }, { index: { forget, forget_places, forget_token: 't' } });
    const button = cards.flatMap((c) => [c, ...c.all]).find((el) => el.tag === 'button');
    button?.fire('click');
    return button ? asked.at(-1) : null;
  };
  assert.equal(press(0, 0), null, 'nothing to forget: no button');
  assert.equal(press(4, 0), 'Forget 4 missing files? Nobody has a place in them. This can\'t be undone.');
  assert.equal(press(4, 1), 'Forget 4 missing files? 1 of them has someone\'s place, and that goes too. This can\'t be undone.');
  assert.equal(press(4, 3), 'Forget 4 missing files? 3 of them have someone\'s place, and those places go too. This can\'t be undone.');
  assert.equal(press(4, 4), 'Forget 4 missing files? All of them have someone\'s place, and those places go too. This can\'t be undone.');
  assert.equal(press(1, 1), 'Forget 1 missing file? Someone has a place in it, and that goes too. This can\'t be undone.');
  assert.equal(press(1, 0), 'Forget 1 missing file? Nobody has a place in it. This can\'t be undone.');
  assert.deepEqual(sent, [], 'a "no" sends nothing');
  delete globalThis.confirm;
});

test('the player\'s words follow the account\'s look on <html data-sub>', () => {
  assert.match(part('function setIdentity(', '\n}\n'), /state\.subtitleLook = document\.documentElement\.dataset\.sub = s\.subtitle_look \|\| "";/);
  assert.match(css, /font-size:calc\(var\(--sub-k, 1\) \* clamp\(15px, min\(4\.6vh, 3\.2vw \+ 0\.5rem\), 54px\)\);/);
  for (const rule of [/\[data-sub\^=s\] \{ --sub-k:0\.8; \}/, /\[data-sub\^=l\] \{ --sub-k:1\.3; \}/,
    /\[data-sub\$=none\] \.player-subs \{ text-shadow:/, /\[data-sub\$=box\] \.player-subs \{[^}]*background:rgb\(0 0 0 \/ 0\.78\)/]) {
    assert.match(css, rule);
  }
});
