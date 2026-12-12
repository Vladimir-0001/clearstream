// Day 37: the sheet browser (tests/sheet_browser.js) sees console.error, so a render test's "no console error" check
// means what it says (docs/SANDBOX.md "Day 37: the sheet browser sees console.error").
// Before, b.errors() kept only uncaught exceptions and unhandled rejections: a page that logged console.error
// passed. Fails before: the console.error page's errors() came back [].
// Run: node --test tests/d37_sheet_browser_errors.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';

// A page small enough to read: open() waits for a shown `main > section`, then its script runs `body`.
const page = (body) => text(`<!doctype html><html><body><main><section id="view-home">fixture</section></main>
<script>${body}</script></body></html>`, 'text/html');

async function errorsOf(body) {
  const b = await launch({ answers: { '/': page(body) } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.readyState === 'complete', { what: 'the fixture to load' });
    // A rejection is reported a task later; give it one.
    await b.evaluate(() => new Promise((r) => setTimeout(r, 0)));
    return await b.errors();
  } finally {
    await b.close();
  }
}

test('a page that calls console.error fails the errors check', { skip }, async () => {
  const errors = await errorsOf(`console.error('the shelf failed', new Error('boom'), { code: 7 });`);
  assert.equal(errors.length, 1, `errors: ${JSON.stringify(errors)}`);
  assert.match(errors[0], /^console\.error: the shelf failed Error: boom\n/);
  assert.match(errors[0], /\{"code":7\}$/);
});

test('an uncaught exception and an unhandled rejection still count', { skip }, async () => {
  const errors = await errorsOf(`setTimeout(() => { throw new Error('thrown late'); }); Promise.reject(new Error('rejected'));`);
  assert.equal(errors.length, 2, `errors: ${JSON.stringify(errors)}`);
  assert.ok(errors.some((e) => /thrown late/.test(e)), `errors: ${JSON.stringify(errors)}`);
  assert.ok(errors.some((e) => /rejected/.test(e)), `errors: ${JSON.stringify(errors)}`);
});

test('a quiet page has none, and console.log, warn and info are not errors', { skip }, async () => {
  assert.deepEqual(await errorsOf(`console.log('hi'); console.warn('careful'); console.info('fyi');`), []);
});

test('an object that will not stringify is still reported', { skip }, async () => {
  assert.deepEqual(await errorsOf(`const o = {}; o.self = o; console.error('loop', o);`), ['console.error: loop [object Object]']);
});
