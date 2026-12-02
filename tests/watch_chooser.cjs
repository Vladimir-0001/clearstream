// A settled release answer ends "More versions may still appear" (docs/GET-AND-PLAY.md "Round 4"): an episode the
// local index has only in a season pack spun for ~35 s while the public sources timed out. Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};

function chooser() {
  const ctx = vm.createContext({});
  vm.runInContext(slice('function chooserLive(', '// Opening a title is intent'), ctx);
  return ctx;
}
const release = (key) => ({ key, title: `Release ${key}` });
const pack = { recommended: true, release: release('a'), alternates: [] };
const answer = (over = {}) => ({ complete: false, settled: false, choices: [pack], packs: [], errors: [], ...over });

test('a settled answer is final for the viewer; an unsettled one still spins', () => {
  const { chooserLive } = chooser();
  assert.equal(chooserLive(answer()), true); // the local index hasn't given anything playable yet
  assert.equal(chooserLive(answer({ settled: true })), false); // a local pack plays it: no spinner
  assert.equal(chooserLive(answer({ complete: true })), false);
  assert.equal(chooserLive(answer({ settled: true, choices: [] })), true); // nothing to show: still checking
  assert.equal(chooserLive(answer({ settled: true }), true), true); // "More versions" asked: wait for them visibly
  assert.equal(chooserLive({ complete: true, choices: [] }), false); // cached answers (no settled field) as before
});

test('a quiet poll re-renders only when what the viewer sees changes', () => {
  const { choicesShown } = chooser();
  const first = answer({ settled: true });
  assert.equal(choicesShown(first), choicesShown({ ...first, queries: [1], pending: ['Public'] }));
  const extra = { ...first, choices: [{ ...pack, alternates: [release('b')] }] };
  assert.notEqual(choicesShown(first), choicesShown(extra)); // a late public version appears in place
  assert.notEqual(choicesShown(first), choicesShown({ ...first, errors: [{ provider: 'X', message: 'timed out' }] }));
  assert.notEqual(choicesShown(first), choicesShown({ ...first, packs: [{ release: release('p'), alternates: [] }] }));
});

test('the chooser uses the settled state for its spinner and its polling', () => {
  const load = slice('const loadChoices = async', 'const openChooser =');
  assert.match(load, /if \(chooserLive\(data, more\) \|\| choicesShown\(data\) !== shown\) renderChoices\(data, target, more\);/);
  assert.match(load, /if \(!chooserLive\(data, more\)\) return; \/\/ a failed quiet poll keeps the settled list/);
  assert.match(source, /const renderChoices = \(data, target, more = false\) => \{\n\s+const live = chooserLive\(data, more\);/);
});
