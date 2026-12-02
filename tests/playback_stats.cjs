// Playback stats panel ("stats for nerds", docs/PLAYBACK-STATS.md): its names, keys and wiring.
// Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');
const ctx = vm.createContext({});
vm.runInContext(source.slice(source.indexOf('const PLAYER_KEYS = ['), source.indexOf('// The player\'s cards that move')).replace(/^const /gm, 'var '), ctx);
const player = source.slice(source.indexOf('async function openPlayer('));

test('every playback mode and server encoder has a name', () => {
  for (const mode of ['direct', 'remux', 'transcode']) assert.ok(ctx.STATS_MODES[mode], mode);
  for (const encoder of ['copy', 'cuda', 'nvenc', 'cpu']) assert.ok(ctx.STATS_ENCODERS[encoder], encoder);
  assert.equal(ctx.STATS_READY.length, 5, 'one name per HTMLMediaElement readyState');
});

test('the shortcut list offers the stats panel', () => {
  assert.ok(ctx.PLAYER_KEYS.some(([keys, what]) => keys.join('') === 'I' && /stats/i.test(what)));
});

test("Netflix's Ctrl+Alt+Shift+D and I work on the error panel too, ahead of the modifier bail-out", () => {
  const combo = player.indexOf('e.code === "KeyD" && e.ctrlKey && e.altKey && e.shiftKey');
  assert.ok(combo > 0);
  assert.ok(combo < player.indexOf('if (failed) return; // the error panel'), 'a failed start still opens the panel');
  assert.ok(combo < player.indexOf('if (e.altKey || e.ctrlKey || e.metaKey'), 'modified keys are ignored after this point');
});

test('Esc closes the panel before the player, and closing the player stops its timer', () => {
  assert.match(player, /if \(!help\.hidden\) showHelp\(false\);\s*else if \(!statsPanel\.hidden\) showStats\(false\);/);
  assert.match(player, /clearTimeout\(idle\);\s*clearInterval\(statsTimer\);/);
});

test('the server half is asked about the current session only, at most every 2 s', () => {
  assert.match(player, /api\(`\/api\/media\/hls\/\$\{session\}\/stats`\)/);
  assert.match(player, /performance\.now\(\) - tally\.askedAt > 2000/);
});

// Day 29: touch opens it with five quick taps on Options (tests/d29_pip.cjs taps it for real), not a long press on the time.
test('five quick taps on Options open the panel on a touch screen', () => {
  assert.match(player, /if \(optTaps > 4\) showStats\(true\);/);
  assert.match(player, /if \(e\.detail === 0\) return;[^\n]*\n\s*optTaps = /, 'a held Enter (detail 0) is not five taps');
  assert.doesNotMatch(player, /tally\.pressed/);
});
