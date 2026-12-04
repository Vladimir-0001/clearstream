// Day 29 subtitles P0 (docs/PLAY-NOW.md "Day 29: finding subtitles that work"): Library health's Find subtitles
// shows the server's answer through the error toast (`toast(ex.message)`, ex from `api()`), and `friendlyError`
// replaces every 5xx with "The server had a problem". These are the press's answers as tests/test_d29_subs_p0.py
// asserts them (status, words): each must reach the screen word for word. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));
const ctx = vm.createContext({});
vm.runInContext(slice('const ERROR_COPY = {', 'class ApiError'), ctx);
vm.runInContext('this.api = { friendlyError };', ctx);
const { friendlyError } = ctx.api;
const path = '/api/media/7/subtitles/find';

const ANSWERS = [
  [404, 'No English subtitles found for this file. Its own subtitles are pictures, which the players can’t show. Try again tomorrow.'],
  [404, 'No English subtitles found for this file. Try again tomorrow.'],
  [409, 'The subtitle service is busy. Try again in a few minutes.'],
  [409, 'The subtitle service didn’t answer. Try again later.'],
  [409, 'Today’s subtitle downloads are used up. More tomorrow.'],
];

test('every Find subtitles answer reaches the toast word for word', () => {
  for (const [status, words] of ANSWERS) assert.equal(friendlyError(status, words, path), words, `${status} ${words}`);
});

test('guard: the 5xx the press used to answer with never showed its words', () => {
  assert.equal(friendlyError(502, 'The subtitle service is busy. Try again in a few minutes.', path),
    'The server had a problem. Try again.');
});
