// An element the app creates with `hidden: true` must really disappear. A class rule such as `display: flex`
// beats the browser's own [hidden] { display: none }; a class rule or the shared important reset must override it.
// Seen 2026-11-17: "Resumed at · Start over" never went away, and an empty "Choose a version" section showed.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

test('every class created hidden is covered by a shared important reset or its own hidden rule', () => {
  const js = fs.readFileSync('app/static/app.js', 'utf8');
  const css = fs.readFileSync('app/static/base.css', 'utf8') + '\n' + fs.readFileSync('app/static/styles.css', 'utf8');
  const globallyHidden = /(^|\n)\[hidden\]\s*\{[^}]*display:\s*none\s*!important/.test(css);
  const classes = new Set();
  for (const m of js.matchAll(/class:\s*"([^"]+)"[^)]*?hidden:\s*true/g)) m[1].split(/\s+/).forEach((c) => classes.add(c));
  assert.ok(classes.has('player-resumed'), 'the scan finds the elements created hidden');
  const escape = (c) => c.replace(/[-]/g, '\\-');
  const missing = [...classes].filter((c) => !globallyHidden &&
    new RegExp(`(^|[\\s,}])\\.${escape(c)}\\s*\\{[^}]*display:\\s*(?!none)`, 'm').test(css) &&
    !new RegExp(`\\.${escape(c)}\\[hidden\\]`).test(css));
  assert.deepEqual(missing, []);
});
