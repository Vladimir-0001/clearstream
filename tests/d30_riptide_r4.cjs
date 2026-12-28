// Day 30, Riptide round 4 (docs/GET-AND-PLAY.md "Day 30: Riptide round 4"). Production 12-03 00:50: a press of an
// episode no copy has (S1 E0) gave up on three season packs, each with 0 content bytes but some metadata traffic
// (11-21 KB/s), and kept all three (/keep) instead of cancelling them: `copyHasData` counted `dlspeed`. Fails before.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const SOURCE = fs.readFileSync('app/static/app.js', 'utf8');
const line = /const copyHasData = [^\n]*/.exec(SOURCE);
assert.ok(line, 'app.js defines copyHasData on one line');
const copyHasData = vm.runInNewContext(`(${line[0].replace(/^const copyHasData = /, '').replace(/;\s*(\/\/.*)?$/, '')})`);

test('a copy with only metadata traffic has no data: closing cancels it', () => {
  assert.equal(copyHasData({ progress: 0, dlspeed: 11738, stream: null }), false);
  assert.equal(copyHasData({ progress: 0, dlspeed: 0 }), false);
  assert.equal(copyHasData(undefined), false);
});

// `pressPlay`'s noCopy, lifted out of app.js with its helpers stubbed: what the wait says when every copy failed.
const noCopyAt = SOURCE.indexOf('  const noCopy = () => {');
assert.ok(noCopyAt >= 0, 'app.js has noCopy');
const noCopySource = SOURCE.slice(noCopyAt, SOURCE.indexOf('\n  };\n', noCopyAt) + 5);
// Texts pass (batch 6): fail(text, retry, link, more) shows `text` as one short line and `more` behind "Details";
// `text` here is both, as a person reads them with Details open, and `caption` the line alone.
let caption;
const noCopy = (notes, carries = false) => {
  const said = [];
  const run = new Function('notes', 'carries', 'sheet', 'clientOffline', 'upper', 'fail', `${noCopySource}\nreturn noCopy();`);
  run(notes, carries, { avail: {} }, () => false, (s) => s.charAt(0).toUpperCase() + s.slice(1), (text, retry = false, link, more) => { caption = text; said.push({ text: [text, more].filter(Boolean).join(' '), retry }); });
  return said[0];
};

test('an episode no copy has says so, with no "try again later" and no Try again (production: S1 E0)', () => {
  const three = ['copy 1: this copy doesn’t include this episode', 'copy 2: this copy doesn’t include this episode',
    'copy 3: this copy doesn’t include this episode'];
  assert.deepEqual(noCopy(three), { text: 'No copy has this episode.', retry: false });
});

test('mixed reasons are no "no copy has this episode": a copy that had it failed for another reason (desk review)', () => {
  for (const notes of [['copy 1: nobody sharing it could be reached in 45 s', 'copy 2: this copy doesn’t include this episode'],
    ['copy 1: this copy doesn’t include this episode', 'copy 2: nobody sharing it could be reached in 45 s']]) {
    const said = noCopy(notes);
    assert.match(said.text, /^No working copy found\. /, notes.join(' | '));
    assert.equal(said.retry, true, 'Try again stays');
  }
});

test('guard: copies that failed for other reasons still offer another try', () => {
  const said = noCopy(['copy 1: nobody sharing it could be reached in 45 s']);
  assert.match(said.text, /^No working copy found\. .*Try again later or choose a different version\.$/);
  assert.equal(said.retry, true);
});

test('guard: a copy with content on the NAS keeps it', () => {
  assert.equal(copyHasData({ progress: 0.004, dlspeed: 0 }), true);
  assert.equal(copyHasData({ progress: 0, stream: { fraction: 0.01 } }), true);
});

test('a download that was already here and given up is said to carry on, in one sentence (bugfinder 224)', () => {
  const one = noCopy(['the download already here: nobody was sending it after 45 s'], true);
  assert.equal(one.text, 'No working copy found. The download already here: nobody was sending it after 45 s. It stays in your library and carries on by itself, so try again later or choose a different version.');
  assert.equal(one.retry, true);
  assert.equal(caption, 'No working copy found.', 'one short line; the reason behind Details');
  const two = noCopy(['the download already here: nobody was sending it after 45 s', 'copy 1: nobody sharing it could be reached in 45 s'], true);
  assert.match(two.text, / The download already here stays in your library and carries on by itself, so try again later or choose a different version\.$/);
});
