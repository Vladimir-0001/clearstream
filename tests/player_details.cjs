// Player details: audio track labels, which forced subtitles come on, speeds and the time readout.
// Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const ctx = vm.createContext({ Intl });
const clock = source.indexOf('function fmtClock(');
vm.runInContext(source.slice(clock, source.indexOf('\n}\n', clock) + 2), ctx);
vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
const plain = (value) => JSON.parse(JSON.stringify(value));

test('two "English · 5.1" tracks are told apart by codec', () => {
  assert.deepEqual(plain(ctx.audioLabels([
    { codec: 'truehd', channels: 6, language: 'eng' },
    { codec: 'ac3', channels: 6, language: 'eng' },
    { codec: 'aac', channels: 2, language: 'eng' },
  ])), ['English · 5.1 · Dolby TrueHD', 'English · 5.1 · Dolby Digital', 'English · Stereo']);
});

test('same codec: the track title, then the track number', () => {
  assert.deepEqual(plain(ctx.audioLabels([
    { codec: 'ac3', channels: 6, language: 'eng', title: 'Theatrical' },
    { codec: 'ac3', channels: 6, language: 'eng', title: 'Extended' },
  ])), ['English · 5.1 · Dolby Digital · Theatrical', 'English · 5.1 · Dolby Digital · Extended']);
  assert.deepEqual(plain(ctx.audioLabels([
    { codec: 'ac3', channels: 6, language: 'eng' },
    { codec: 'ac3', channels: 6, language: 'eng' },
  ])), ['English · 5.1 · Dolby Digital · Track 1', 'English · 5.1 · Dolby Digital · Track 2']);
});

test('distinct tracks keep their short labels', () => {
  assert.deepEqual(plain(ctx.audioLabels([
    { codec: 'dts', profile: 'DTS-HD MA', channels: 8, language: 'eng' },
    { codec: 'ac3', channels: 6, language: 'fre' },
  ])), ['English · 7.1', 'French · 5.1']);
});

// Day 28: which subtitles come on by themselves is the server's rule (app/language.py, tested in
// tests/test_d28_subtitles.py, Hollowmere's and SDH's cases included); the player only says whether the soundtrack is
// in another language than the account's.
test('the soundtrack is foreign only when both languages are known and differ', () => {
  assert.equal(ctx.foreignAudio('kor', 'en-US'), true);
  assert.equal(ctx.foreignAudio('eng', 'en-US'), false);
  assert.equal(ctx.foreignAudio('und', 'en'), false);
  assert.equal(ctx.foreignAudio(undefined, 'en'), false);
});

test('speeds are in order, with normal speed among them', () => {
  const speeds = plain(vm.runInContext('PLAYER_SPEEDS', ctx)); // a const: not a property of the context
  assert.deepEqual(speeds, [...speeds].sort((a, b) => a - b));
  assert.ok(speeds.includes(1));
  assert.deepEqual([speeds[0], speeds.at(-1)], [0.5, 2]);
});

test('the time readout: signed time left, or elapsed / total', () => {
  assert.equal(ctx.playerClock(754, 6300, true), '−1:32:26');
  assert.equal(ctx.playerClock(754, 6300, false), '12:34 / 1:45:00');
  assert.equal(ctx.playerClock(65, 0, true), '1:05', 'no known duration: elapsed only');
});
