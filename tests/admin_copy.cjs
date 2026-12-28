// Plain-language errors, the one date style, and storage shown per disk. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));
const ctx = vm.createContext({ Intl, Date });
vm.runInContext(slice('const ERROR_COPY = {', 'class ApiError'), ctx);
const system = fs.readFileSync('app/static/system.js', 'utf8'); // day 37 lean: Settings' page's own file
vm.runInContext(system.slice(system.indexOf('const FOLDER_NAMES ='), system.indexOf('// Settings are grouped')), ctx);
vm.runInContext(slice('const DATE_FORMAT =', 'function timeEl('), ctx);
vm.runInContext('this.api = { friendlyError, storageDisks, fmtAgo };', ctx);
const { friendlyError, storageDisks, fmtAgo } = ctx.api;

test('server failures never show status codes or exception names', () => {
  assert.equal(friendlyError(500, 'Internal Server Error'), 'The server had a problem. Try again.');
  assert.equal(friendlyError(503, 'qBittorrent is unavailable. Check that the container is running.'), 'The server had a problem. Try again.');
  assert.equal(friendlyError(502, 'Could not fetch torrent: ConnectError'), 'The server had a problem. Try again.');
  assert.equal(friendlyError(0, null), 'Can’t reach Static. Check your connection.');
  assert.equal(friendlyError(418, undefined), 'Something went wrong. Try again.');
});
test('session, access and rate limits read the same everywhere', () => {
  assert.equal(friendlyError(401, 'Authentication required', '/api/library'), 'Your session expired — sign in again.');
  assert.equal(friendlyError(403, 'Missing or invalid CSRF token', '/api/catalogs'), 'You don’t have access to that.');
  assert.equal(friendlyError(429, 'Rate limit exceeded; retry in 12 s', '/api/auth/login'), 'Too many requests — try again in a moment.');
  assert.equal(friendlyError(507, 'Not enough free space'), 'Your library is full. Ask the person who runs this server to free some space.');
});
test('messages written for people are kept', () => {
  assert.equal(friendlyError(422, 'That username is taken'), 'That username is taken');
  assert.equal(friendlyError(404, 'You don’t follow this show'), 'You don’t follow this show');
  // A wrong password is the sign-in form's own message, not "session expired".
  assert.equal(friendlyError(401, 'Invalid username or password', '/api/auth/login'), 'Invalid username or password');
});
test('developer messages and validation dumps are replaced', () => {
  assert.equal(friendlyError(404, 'Not Found'), 'We couldn’t find that. It may have been removed.');
  assert.equal(friendlyError(422, [{ loc: ['body', 'password'], msg: 'String should have at least 12 characters' }]),
    'Some details aren’t valid. Check them and try again.');
  assert.equal(friendlyError(422, 'ValueError'), 'Some details aren’t valid. Check them and try again.');
  assert.equal(friendlyError(400, 'Request failed (400)'), 'That didn’t work. Check the details and try again.');
});

test('dates: relative while recent, then one absolute format', () => {
  const now = Date.now() / 1000;
  assert.equal(fmtAgo(now - 5), 'Just now');
  assert.equal(fmtAgo(now - 5 * 60), '5 min ago');
  assert.equal(fmtAgo(now - 3 * 3600), '3 hours ago');
  assert.equal(fmtAgo(now - 3600), '1 hour ago');
  assert.equal(fmtAgo(now - 8 * 86400), '8 days ago');
  assert.equal(fmtAgo(null), 'Never');
  assert.equal(fmtAgo(null, { inline: true }), 'never');
  assert.equal(fmtAgo(now - 5, { inline: true }), 'just now');
  const old = Date.UTC(2026, 10, 1, 15, 52) / 1000;
  // The viewer's own locale, like every other date in the app (round 2: en-GB was hard-coded here only).
  const local = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' }).format(old * 1000);
  assert.equal(fmtAgo(old), local);
  assert.match(fmtAgo(old), /2026/);
  assert.equal(fmtAgo(old, { inline: true }), local);  // a date is never lower-cased
  assert.doesNotMatch(source, /"en-GB"/);
});

test('folders on one disk are shown once, with friendly names', () => {
  const disk = { total_bytes: 100, used_bytes: 40, free_bytes: 60 };
  const rows = storageDisks([
    { name: 'downloads', device: 7, ...disk }, { name: 'data', device: 7, ...disk },
    { name: 'config', device: 7, ...disk }, { name: 'media1', device: 9, total_bytes: 50, used_bytes: 1, free_bytes: 49 },
  ]);
  assert.deepEqual([...rows.map((r) => r.name)], ['Downloads, App data, Settings', 'Media 1']);
  assert.equal(rows[0].free_bytes, 60);
  // An older server without device ids still folds folders that report identical figures.
  assert.equal(storageDisks([{ name: 'downloads', ...disk }, { name: 'data', ...disk }]).length, 1);
});
