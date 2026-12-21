// Day 38: binge-ahead's once-only offer (app/static/binge.js; docs/GET-AND-PLAY.md "Binge-ahead"). Renders the card
// with a tiny element builder (no browser): showing it records "not now" before anything else, Yes turns binge-ahead
// (its own opt-in, never the openings switch) on with the rights acknowledgement after that, Not now removes it, and a
// failed Yes says why and can be pressed again. The card says what it does, about how much space, and how to turn it off.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const SRC = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'binge.js'), 'utf8');
const load = () => import('data:text/javascript,' + encodeURIComponent(SRC)).then((m) => m.default);

function h(tag, attrs, ...kids) {
  const el = { tag, attrs: attrs || {}, kids: kids.flat(), disabled: false, removed: false };
  el.remove = () => { el.removed = true; };
  el.replaceChildren = (...k) => { el.kids = k; };
  return el;
}
const text = (el) => (typeof el === 'string' ? el : el.kids.map(text).join(' '));
const find = (el, words) => (typeof el === 'string' ? null
  : el.tag === 'button' && text(el) === words ? el : el.kids.map((k) => find(k, words)).find(Boolean) || null);
const tick = () => new Promise((r) => setImmediate(r));

function setup(fail = false) {
  const calls = [];
  const toasts = [];
  const box = { after: (card) => { box.card = card; } };
  const api = (url, opts) => {
    calls.push([url, opts.method, JSON.stringify(opts.json)]);
    return fail && opts.json.on ? Promise.reject(new Error('Could not switch it on')) : Promise.resolve({});
  };
  return { box, calls, toasts, deps: { h, api, toast: (m, kind) => toasts.push([m, kind]) } };
}

test('the offer renders after the box and records "not now" on display', async () => {
  const offer = await load();
  const { box, calls, deps } = setup();
  offer(box, deps);
  assert.ok(box.card, 'placed after the smart box');
  assert.match(text(box.card), /Have the next episode ready before this one ends\?/);
  assert.match(text(box.card), /right to download/);
  assert.match(text(box.card), /about one episode of space \(usually 1–4 GB\)/, 'roughly how much space');
  assert.match(text(box.card), /Turn it off any time in Settings\./, 'how to turn it off');
  assert.doesNotMatch(text(box.card), /My List/, 'openings are not part of this consent');
  assert.deepEqual(calls, [['/api/ready-ahead/binge', 'PUT', '{"on":false,"attest_rights":false}']]);
});

test('Yes turns it on after the "not now" and says how to switch it off', async () => {
  const offer = await load();
  const { box, calls, deps } = setup();
  offer(box, deps);
  const yes = find(box.card, 'Yes');
  yes.attrs.onclick({ target: yes });
  assert.equal(yes.disabled, true);
  await tick(); await tick();
  assert.deepEqual(calls[1], ['/api/ready-ahead/binge', 'PUT', '{"on":true,"attest_rights":true}']);
  assert.match(text(box.card), /On\. Turn it off any time in Settings\./);
  assert.ok(calls.every(([url]) => url === '/api/ready-ahead/binge'), 'never the openings switch');
});

test('Not now removes the card and turns nothing on', async () => {
  const offer = await load();
  const { box, calls, deps } = setup();
  offer(box, deps);
  find(box.card, 'Not now').attrs.onclick();
  assert.equal(box.card.removed, true);
  assert.equal(calls.length, 1);
});

test('a failed Yes says why and can be pressed again', async () => {
  const offer = await load();
  const { box, toasts, deps } = setup(true);
  offer(box, deps);
  const yes = find(box.card, 'Yes');
  yes.attrs.onclick({ target: yes });
  await tick(); await tick();
  assert.deepEqual(toasts, [['Could not switch it on', 'error']]);
  assert.equal(yes.disabled, false);
});
