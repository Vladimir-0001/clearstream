// Admin pages: automatic events are not credited to a person, and slow actions say they are still working
// (live audit 2026-11-17). Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to, text = source) => text.slice(text.indexOf(from), text.indexOf(to, text.indexOf(from)));
// The activity log moved to the administrator's own file (lean, day 31).
const accounts = fs.readFileSync('app/static/accounts.js', 'utf8');
const activity = () => `${between('const ACTIVITY = {', 'const ACTIVITY_PAGE', accounts)}\n${between('function activityItem(', 'const PASSWORD_FIELDS', accounts)}`;
const el = (props = {}, ...children) => ({ props, children, isConnected: true, textContent: '' });
const text = node => typeof node === 'string' ? node : node.textContent || (node.children ?? []).map(text).join('');

test('ready-ahead clean-ups read "Automatic", not the account they ran for', () => {
  const context = vm.createContext({ h: (_tag, props, ...children) => el(props, ...children.flat()) });
  vm.runInContext(`${activity()}
    globalThis.timeEl = () => "";`, context);
  const item = context.activityItem({ action: 'ready-ahead-removed', username: 'admin', title: 'Nosferatu', created_at: 1 });
  assert.match(text(item), /^Automatic cleared the ready-to-play start of Nosferatu for admin$/);
  assert.equal(item.props.class, 'is-automatic');
  const own = context.activityItem({ action: 'create-account', username: 'admin', title: 'ana', created_at: 1 });
  assert.match(text(own), /^admin created the account ana$/);
});

test('a busy label turns into "Still working…" after 3 s, unless the action ended first', () => {
  const timers = [];
  const context = vm.createContext({ setTimeout: (fn, ms) => timers.push({ fn, ms }) - 1, clearTimeout: id => { timers[id].fn = () => {}; } });
  vm.runInContext(between('function stillWorking(', '// A press that may wait'), context);
  const slow = el(), quick = el();
  slow.textContent = quick.textContent = 'Saving…';
  context.stillWorking(slow);
  const stop = context.stillWorking(quick);
  stop();
  timers.forEach(t => { assert.equal(t.ms, 3000); t.fn(); });
  assert.equal(slow.textContent, 'Still working…');
  assert.equal(quick.textContent, 'Saving…');
});

test('ready-ahead fetches and sign-in protection read as automatic, not as an account', () => {
  const context = vm.createContext({ h: (_tag, props, ...children) => el(props, ...children.flat()) });
  vm.runInContext(`${activity()}
    globalThis.timeEl = () => "";`, context);
  const fetched = context.activityItem({ action: 'ready-ahead-added', username: 'admin', title: 'Nosferatu (1922)', created_at: 1 });
  assert.match(text(fetched), /^Automatic fetched the ready-to-play start of Nosferatu \(1922\) for admin$/);
  const cycled = context.activityItem({ action: 'ready-ahead-cycled', username: 'admin', title: 'Nosferatu (1922)', created_at: 1 });
  assert.match(text(cycled), /^Automatic fetched and later cleared/);
  const slowed = context.activityItem({ action: 'login-slowed', username: 'security', title: 'rowan', created_at: 1 });
  assert.match(text(slowed), /^Sign-in protection slowed sign-in to rowan from new devices/);
  const removed = context.activityItem({ action: 'remove-download', username: 'ana', title: '', created_at: 1 });
  assert.match(text(removed), /^ana removed a download from the download list \(files kept\)$/);
});
