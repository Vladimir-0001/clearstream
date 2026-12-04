// Scrub bubble maths and the TV-code input. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const ctx = vm.createContext({});
vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
// Link a TV is link.js's since the lean pass (day 31).
const linkSource = fs.readFileSync('app/static/link.js', 'utf8');
vm.runInContext(linkSource.slice(linkSource.indexOf('function formatUserCode('), linkSource.indexOf('let linkSeq')), ctx);

const tp = { interval: 10, width: 320, height: 180, columns: 5, rows: 5, count: 60, sheets: ['/s/0.jpg', '/s/1.jpg', '/s/2.jpg'] };
const tile = (t, w = 320) => JSON.parse(JSON.stringify(ctx.trickplayTile(tp, t, w)));

test('first frame at full size', () => {
  assert.deepEqual(tile(0), { url: '/s/0.jpg', index: 0, sheet: 0, size: '1600px 900px', position: '0px 0px', height: 180 });
});
test('the nearest frame is shown', () => {
  assert.equal(tile(14.9).index, 1);
  assert.equal(tile(15).index, 2);
  assert.equal(tile(176).index, 18);
});
test('the 7th frame is row 2, column 2', () => assert.equal(tile(60).position, '-320px -180px'));
test('frame 25 opens the second sheet', () => {
  const t = tile(250);
  assert.equal(t.url, '/s/1.jpg');
  assert.equal(t.position, '0px 0px');
});
test('drawn at half size, offsets scale too', () => {
  const t = tile(60, 160);
  assert.equal(t.size, '800px 450px');
  assert.equal(t.position, '-160px -90px');
  assert.equal(t.height, 90);
});
test('times past the end show the last frame', () => assert.equal(tile(99999).index, 59));
test('negative times show the first frame', () => assert.equal(tile(-5).index, 0));
test('no thumbnails, no tile', () => {
  assert.equal(ctx.trickplayTile(null, 5, 160), null);
  assert.equal(ctx.trickplayTile({ ...tp, sheets: [] }, 5, 160), null);
  assert.equal(ctx.trickplayTile(tp, NaN, 160), null);
});

test('bubble follows the thumb in the middle', () => assert.equal(ctx.scrubTipLeft(0.5, 1014, 192), 7 + 0.5 * 1000));
test('bubble stays inside the bar at the start', () => assert.equal(ctx.scrubTipLeft(0, 1000, 192), 96));
test('bubble stays inside the bar at the end', () => assert.equal(ctx.scrubTipLeft(1, 1000, 192), 904));
test('a bar narrower than the bubble centres it', () => assert.equal(ctx.scrubTipLeft(0.9, 100, 144), 50));

test('pointer to time maps the thumb travel', () => {
  assert.equal(ctx.scrubTimeAt(7, 0, 1014, 6000), 0);
  assert.equal(ctx.scrubTimeAt(507, 0, 1014, 6000), 3000);
  assert.equal(ctx.scrubTimeAt(2000, 0, 1014, 6000), 6000);
  assert.equal(ctx.scrubTimeAt(-50, 0, 1014, 6000), 0);
  assert.equal(ctx.scrubTimeAt(100, 0, 0, 6000), 0);
});

test('TV codes are formatted while typing', () => {
  assert.equal(ctx.formatUserCode('k7q'), 'K7Q');
  assert.equal(ctx.formatUserCode('k7q4'), 'K7Q-4');
  assert.equal(ctx.formatUserCode(' k7q 4m2 '), 'K7Q-4M2');
  assert.equal(ctx.formatUserCode('K7Q-4M2-EXTRA'), 'K7Q-4M2');
  assert.equal(ctx.formatUserCode(null), '');
});
