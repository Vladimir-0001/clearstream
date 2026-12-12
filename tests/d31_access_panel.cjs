'use strict';
// Day 31: Settings → Connectors' ways in and VPN (app/static/connectors.js; docs/CONNECTORS.md). The page offers only
// the buttons the server's card allows (#378 S1, S7): never Connect beside a tunnel set up outside or one it can't
// see, never Test or Switch for a VPN set up outside or without the helper. D31_CONNECTORS runs it against another
// source (the base, for fail-before).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const part = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)));

class El {
  constructor(tag) { this.tag = tag; this.nodeType = 1; this.attrs = {}; this.nodes = []; this.listeners = {}; this.value = ''; this.style = { setProperty() {} }; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  set className(v) { this.attrs.class = v; }
  get className() { return this.attrs.class ?? ''; }
  set textContent(v) { this.nodes = [String(v)]; }
  get textContent() { return this.nodes.map((n) => (typeof n === 'string' ? n : n.textContent)).join(''); }
  append(...cs) { for (const c of cs) if (c != null) this.nodes.push(c); }
  replaceChildren(...cs) { this.nodes = []; this.append(...cs); }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  get dataset() { return (this._dataset ??= {}); }
  get firstChild() { return this.nodes[0] ?? null; }
  get all() { return [this, ...this.nodes.filter((n) => typeof n !== 'string').flatMap((n) => n.all)]; }
  find(fn) { return this.all.find(fn); }
}
const document = { createElement: (tag) => new El(tag), createTextNode: (text) => text, images: [] };
const ctx = vm.createContext({ document, Node: El, URL, Set, WeakRef: undefined });
vm.runInContext(`${part('function h(', '// Icons come from')}; this.h = h;`, ctx);

const card = (name, extra) => ({ name, outside: false, words: '', address: '', actions: [], ...extra });
async function render(cards) {
  const file = process.env.D31_CONNECTORS || path.resolve('app/static/connectors.js');
  const { default: connectorsPanel } = await import(`${file}?${Math.random()}`);
  const api = async (p) => (p === '/api/admin/connectors' ? { connectors: [] }
    : { helper: true, can_act: true, cards, providers: [], labels: {} });
  const panel = (_icon, title, ...children) => { const el = new El('section'); el.append(title, ...children); return el; };
  const root = connectorsPanel({ h: ctx.h, api, panel, toast: () => {} });
  await new Promise((r) => setTimeout(r, 0));
  await new Promise((r) => setTimeout(r, 0));
  const section = (label) => root.find((n) => n.tag === 'section' && n.attrs['aria-label'] === label);
  const buttons = (label) => section(label).all.filter((n) => n.tag === 'button').map((b) => b.textContent);
  return { section, buttons };
}

test('a tunnel set up outside, or one it cannot see, offers no Connect; an off one with the helper does', async () => {
  const { buttons, section } = await render([
    card('cloudflare', { state: 'unknown', words: 'Can’t check from here without the host helper.', token_set: true }),
    card('tailscale', { state: 'off', words: 'Off.', actions: ['connect'], key_set: true }),
    card('vpn', { state: 'unknown', candidate: null, can_test: false, can_switch: false, restarts: '' }),
  ]);
  assert.ok(!buttons('Cloudflare Tunnel').includes('Connect'), 'unknown: no second tunnel');
  assert.ok(!buttons('Cloudflare Tunnel').includes('Disconnect'));
  assert.ok(buttons('Tailscale').includes('Connect'));
  assert.match(section('Cloudflare Tunnel').textContent, /Can’t check from here/);
});

test('an outside VPN: Test with another key, never Switch; Switch only for Clearstream’s own after a passed test', async () => {
  const saved = { label: 'Proton VPN' };
  const passed = { ok: true, country: 'Switzerland', forwarded_port: 51413 };
  let r = await render([card('cloudflare', { state: 'outside', outside: true }), card('tailscale', { state: 'outside', outside: true }),
    card('vpn', { state: 'outside', outside: true, candidate: saved, test: passed, can_test: true, can_switch: false, restarts: 'x' })]);
  assert.deepEqual(r.buttons('VPN for downloads').filter((b) => /Switch|Test/.test(b)), ['Test connection']);
  r = await render([card('cloudflare', { state: 'off', actions: ['connect'] }), card('tailscale', { state: 'off', actions: ['connect'] }),
    card('vpn', { state: 'outside', outside: true, candidate: saved, test: null, can_test: false, can_switch: false, restarts: 'x' })]);
  assert.ok(!r.buttons('VPN for downloads').some((b) => /Switch|Test/.test(b)));
  assert.match(r.section('VPN for downloads').textContent, /won’t switch a VPN set up outside it/);
  r = await render([card('cloudflare', { state: 'off', actions: ['connect'] }), card('tailscale', { state: 'off', actions: ['connect'] }),
    card('vpn', { state: 'connected', candidate: saved, test: passed, can_test: true, can_switch: true, switch_ready: true, restarts: 'x' })]);
  const vpn = r.section('VPN for downloads');
  const sw = vpn.find((n) => n.tag === 'button' && n.textContent === 'Switch to Proton VPN');
  assert.ok(sw && sw.attrs.disabled === undefined, 'offered, and enabled after a passed test of this set-up');
  // #378 re-review 6: an older pass (of another set-up) leaves Switch offered but disabled; the server says why.
  r = await render([card('cloudflare', { state: 'off', actions: ['connect'] }), card('tailscale', { state: 'off', actions: ['connect'] }),
    card('vpn', { state: 'connected', candidate: saved, test: null, can_test: true, can_switch: true, switch_ready: false, restarts: 'x' })]);
  const waiting = r.section('VPN for downloads').find((n) => n.tag === 'button' && n.textContent === 'Switch to Proton VPN');
  assert.ok(waiting && waiting.attrs.disabled !== undefined, 'disabled until this set-up passed');
});

test('#528 r2 follow-up 1: with the helper’s VPN switch off, the card says so, not “needs the host helper” or “couldn’t check”', async () => {
  const off = 'Switching the VPN from here is turned off on this server, and so is the key check a WireGuard test needs. docs/CONNECTORS.md says how to turn them on.';
  const doors = [card('cloudflare', { state: 'off', actions: ['connect'] }), card('tailscale', { state: 'off', actions: ['connect'] })];
  let r = await render([...doors, card('vpn', { state: 'connected', candidate: { label: 'Proton VPN' }, test: null, key_unchecked: true,
    can_test: false, can_switch: false, restarts: 'x', off })]);
  let words = r.section('VPN for downloads').textContent;
  assert.ok(words.includes(off));
  assert.ok(!/need the host helper|Couldn’t check that this key/.test(words), words);
  assert.ok(!r.buttons('VPN for downloads').some((b) => /Switch|Test/.test(b)));
  // An OpenVPN set-up can still be tested (no key to check); Switch stays off and the card says why.
  r = await render([...doors, card('vpn', { state: 'connected', candidate: { label: 'Proton VPN' }, test: null,
    can_test: true, can_switch: false, restarts: 'x', off })]);
  assert.deepEqual(r.buttons('VPN for downloads').filter((b) => /Switch|Test/.test(b)), ['Test connection']);
  assert.ok(r.section('VPN for downloads').textContent.includes(off));
  // A VPN set up outside keeps its own words.
  r = await render([...doors, card('vpn', { state: 'outside', outside: true, candidate: { label: 'Proton VPN' }, test: null,
    can_test: false, can_switch: false, restarts: 'x', off })]);
  words = r.section('VPN for downloads').textContent;
  assert.match(words, /won’t switch a VPN set up outside it/);
  assert.ok(!words.includes(off));
});
