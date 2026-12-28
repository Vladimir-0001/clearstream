'use strict';
// Day 39: Settings -> About -> Report a problem (docs/OPERATIONS.md "Report a problem"). The report names no person,
// title or path, the press copies it and opens the issue form with it filled in, and a blank issues_url says reports
// are off. report.js holds it, loaded on the press (settings.js report opens the tab first, for Safari).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const settingsFile = process.env.D39_SETTINGS || path.resolve('app/static/settings.js');
const reportFile = process.env.D39_REPORT || path.resolve('app/static/report.js');
const system = fs.readFileSync(process.env.D39_SYSTEM || 'app/static/system.js', 'utf8');

class El {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.nodes = []; this.listeners = {}; this.removed = false; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...cs) { for (const c of cs) if (c != null) this.nodes.push(c); }
  addEventListener(t, fn) { (this.listeners[t] ??= []).push(fn); }
  remove() { this.removed = true; }
  get textContent() { return this.nodes.map((n) => (typeof n === 'string' ? n : n.textContent)).join(''); }
}
function h(tag, attrs = {}, ...children) {
  const el = new El(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v); else el.setAttribute(k, v);
  }
  el.append(...children.flat());
  return el;
}
const REPORT = {
  version: '0.39.0', release: 'abc123', python: '3.12.3', os: 'Linux', arch: 'x86_64', container: true,
  uptime_hours: 5.5, downloads: 'ok', sources_checked: 4, sources_failing: 1, media_folders: 2, log_file: 'ok',
  recent_errors: [{ logger: 'app.qbit', level: 'ERROR', where: 'qbit:120', error: 'TimeoutError', count: 3, last_seen: '2026-12-11T10:00:00Z' }],
  issues_url: 'https://example.invalid/issues/new',
};

function browser() {
  const opened = [], copied = [], toasts = [];
  const tab = { location: { href: '' }, opener: 'me', close() { this.closed = true; } };
  Object.assign(globalThis, {
    innerWidth: 390, innerHeight: 844, devicePixelRatio: 3,
    screen: { width: 390, height: 844 },
    matchMedia: () => ({ matches: false }),
    window: { open: (u) => { opened.push(u); return tab; } },
    location: { assign: (u) => opened.push(u) },
  });
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
    userAgent: 'Mozilla/5.0 (iPhone) TestKit', maxTouchPoints: 5, clipboard: { writeText: async (t) => { copied.push(t); } },
  } });
  return { opened, copied, toasts, tab, toast: (m, k) => toasts.push([m, k]) };
}

test('the report says the install and browser facts and the error kinds, nothing else', async () => {
  const { reportText } = await import(reportFile);
  const text = reportText(REPORT, { ua: 'UA/1', screen: '390×844@3x', viewport: '390×844', standalone: true, touch: true });
  assert.match(text, /Static 0\.39\.0 \(app abc123\), Python 3\.12\.3, Linux x86_64, in a container/);
  assert.match(text, /sources failing 1\/4/);
  assert.match(text, /installed app · touch/);
  assert.match(text, /- 3× ERROR app\.qbit qbit:120 TimeoutError \(last 2026-12-11T10:00:00Z\)/);
  assert.match(reportText({ ...REPORT, recent_errors: [] }, { ua: '', screen: '', viewport: '' }), /No server errors in the last 24 h\./);
});

test('the press opens a tab at once, then report.js copies the report and fills in the bug form, no console error', async () => {
  const { report } = await import(settingsFile);
  const { default: send } = await import(reportFile);
  const b = browser();
  const btn = report({ h, api: null, toast: b.toast });
  assert.equal(btn.textContent, 'Report a problem');
  const loading = btn.listeners.click[0]();  // node can't load "/static/report.js": the tab is open before the import
  assert.deepEqual(b.opened, ['about:blank']);
  await loading;
  assert.equal(b.tab.closed, true, 'a report.js that fails to load closes its tab');
  assert.equal(b.toasts.pop()[1], 'error');
  b.tab.closed = false;
  const errors = [], err = console.error;
  console.error = (...a) => errors.push(a);
  try {
    await send({ api: async (u) => { assert.equal(u, '/api/system/report'); return REPORT; }, toast: b.toast }, b.tab);
  } finally { console.error = err; }
  assert.deepEqual(errors, []);
  assert.equal(b.copied.length, 1);
  assert.match(b.copied[0], /TestKit/);
  assert.match(b.copied[0], /Screen 390×844@3x · window 390×844 · browser tab · touch/);
  assert.equal(b.tab.opener, null);
  const url = new URL(b.tab.location.href);
  assert.equal(url.origin + url.pathname, 'https://example.invalid/issues/new');
  assert.equal(url.searchParams.get('template'), 'bug.yml');
  assert.equal(url.searchParams.get('diagnostics'), b.copied[0]);
  assert.equal(b.toasts.at(-1)[1], 'success');
});

test('a blank issues_url or a failed report closes the tab and says why', async () => {
  const { default: send } = await import(reportFile);
  const b = browser();
  await send({ api: async () => ({ ...REPORT, issues_url: null }), toast: b.toast }, b.tab);
  assert.equal(b.tab.closed, true);
  assert.deepEqual(b.toasts.at(-1), ['Problem reports are switched off on this server.', 'error']);
  b.tab.closed = false;
  await send({ api: async () => { throw new Error('Couldn’t reach the server.'); }, toast: b.toast }, b.tab);
  assert.equal(b.tab.closed, true);
  assert.deepEqual(b.toasts.at(-1), ['Couldn’t reach the server.', 'error']);
  assert.equal(b.copied.length, 0);
});

test('only the administrator gets the button, in About beside Run setup again', () => {
  const about = system.slice(system.indexOf('settingsGroup("About"'));
  assert.match(about, /state\.admin && !state\.playerOnly \? h\("div", \{ class: "device-buttons" \},[\s\S]*?Run setup again[\s\S]*?m\.report\?\.\(\{ h, api, toast \}\)\) : null/);
});
