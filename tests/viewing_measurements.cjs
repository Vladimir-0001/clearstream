'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const { report, deadline, limit } = require('../scripts/viewing/replay.js');

// The exact recorder wire format. All timestamps are quarter-second offsets.
const example = [
  [0, 'search'], [4, 'open'], [8, 'down'], [8, 'play'], [9, 'response'], [10, 'wait'],
  [24, 'frame'], [26, 'cue'], [40, 'stall'], [48, 'recover'], [60, 'seek'], [64, 'recover'],
  [70, 'close'], [74, 'down'], [75, 'lost'], [77, 'down'], [77, 'resume'], [81, 'frame'],
  [100, 'next'], [104, 'error'], [106, 'retry'], [108, 'wait'], [110, 'close'],
  [120, 'play'], [126, 'stop'],
];
if (process.argv.includes('--example')) {
  process.stdout.write(JSON.stringify(report(example), null, 2) + '\n');
} else {
  test('the natural timeline keeps failures and missing outcomes outside success timings', () => {
    const { observed: o } = report(example);
    assert.deepEqual(o.outcomes, { advancing: 2, closedBeforeFrame: 1, replaced: 1, censored: 1 });
    assert.deepEqual(o.frameCoverage, [2, 5]);
    assert.equal(o.counts.lost, 1);
    assert.equal(o.noResponse, 1);
    assert.equal(o.repeatedWhilePending, 1);
    assert.equal(o.byAction.retry.medianSeconds, null);
    assert.equal(o.byAction.resume.medianSeconds, 1);
    assert.equal(o.searchToOpen.medianSeconds, 1);
    assert.equal(o.openToClick.medianSeconds, 1);
    assert.equal(o.searchToFrame.medianSeconds, 6);
    assert.equal(o.clickToFrame.medianSeconds, 2.5);
    assert.equal(o.stallRecovery.medianSeconds, 2);
    assert.equal(o.seekRecovery.medianSeconds, 1);
    assert.equal(o.subtitleSync, 'unknown');
  });

  test('empty, cancelled, missing releases, interrupted seeks and stale recoveries', () => {
    const empty = report([[0, 'stop']]);
    assert.equal(empty.observed.clickToFrame.medianSeconds, null);
    assert.ok(empty.projected.runs.every(x => x.peak === 0));
    const { observed: o } = report([[0, 'down'], [1, 'cancelPointer'], [2, 'play'], [4, 'frame'],
      [6, 'seek'], [8, 'seek'], [10, 'close'], [13, 'recover'], [14, 'down'], [14, 'stop']]);
    assert.equal(o.unrecovered, 2);
    assert.equal(o.seekRecovery.n, 0);
    assert.equal(o.pointerCensored, 1);
    assert.equal(o.counts.cancelPointer, 1);
  });

  test('only paced durations are measured, overlap exercises worker admission and idle expiry', () => {
    const result = report(example);
    assert.deepEqual(report(example), result);
    const [one, ten, hundred, compressed, , burst, storm, month] = result.projected.runs;
    assert.deepEqual([one.offered, ten.offered, hundred.offered], [5, 50, 500]);
    assert.equal(hundred.overflow, 0);
    assert.ok(compressed.peak > ten.peak);
    assert.equal(burst.overflow, 30);
    assert.equal(storm.overflow, 480);
    assert.equal(storm.peak, 4);
    assert.equal(month.cold, 30);
    assert.equal(month.arrivalWindowSeconds, 29 * 86400 + 31.5);
    for (const r of result.projected.runs) assert.equal(r.cold + r.warm + r.overflow, r.offered);
    assert.equal(result.observed.clickToFrame.n, 2);
  });

  test('bounded input, fixed vocabulary, generic failure even for sensitive malformed rows', () => {
    const max = Array.from({ length: limit - 1 }, () => [0, 'play']);
    const capped = report([...max, [deadline, 'stop']]);
    assert.equal(capped.projected.runs[6].offered, (limit - 1) * 100);
    for (const sample of [[], [[0, 'play']], [[0, 'stop'], [1, 'stop']], [[0.5, 'stop']],
      [[-1, 'stop']], [[deadline + 1, 'stop']], [[0, 'stop', 'SECRET']], [[0, 'SECRET'], [1, 'stop']],
      [[9, 'play'], [8, 'stop']], [...max, [1, 'play'], [1, 'stop']]]) {
      assert.throws(() => report(sample), { message: 'Invalid sample' });
    }
  });

  test('popup requires an explicit click and private active tab, pins the document and scrubs failures', async () => {
    const manifest = require('../scripts/viewing/manifest.json');
    assert.deepEqual(manifest.permissions, ['activeTab', 'scripting']);
    for (const k of ['host_permissions', 'content_scripts', 'background', 'externally_connectable']) {
      assert.equal(k in manifest, false);
    }
    const source = readFileSync(require.resolve('../scripts/viewing/arm.js'), 'utf8');
    const buttons = [{}, {}, {}], status = {}, calls = [], ports = [];
    const node = () => ({ append() {}, replaceChildren(...items) { this.items = items; } });
    const results = node();
    let shell = false, incognito = false, closed = 0, timeout;
    const chrome = {
      extension: { inIncognitoContext: false }, runtime: {},
      tabs: {
        query: async () => [{ active: true, incognito, id: 11 }],
        connect(id, options) {
          const connection = {
            id, options, disconnect() {},
            onMessage: { addListener(fn) { connection.receive = fn; } },
            onDisconnect: { addListener(fn) { connection.lost = fn; } },
            postMessage(cmd) { connection.command = cmd; },
          };
          ports.push(connection);
          return connection;
        },
      },
      scripting: { executeScript: async options => {
        calls.push(options);
        if (!shell) throw Error('SECRET');
        return [{ result: 'invitation', documentId: 'fixture' }];
      } },
    };
    vm.runInNewContext(source, {
      chrome, window: { close: () => closed++, addEventListener() {} },
      setTimeout(fn) { timeout = fn; }, clearTimeout() { timeout = null; },
      document: { querySelectorAll: () => buttons, createElement: node,
        querySelector: s => s === '#results' ? results : status },
    });
    assert.equal(calls.length, 0);
    await buttons[0].onclick();
    chrome.extension.inIncognitoContext = true;
    await buttons[0].onclick();
    assert.equal(calls.length, 0);
    incognito = true;
    await buttons[0].onclick();
    assert.doesNotMatch(status.textContent, /SECRET/);
    assert.equal(ports.length, 0);
    shell = true;
    await buttons[0].onclick();
    assert.equal(calls[1].target.tabId, 11);
    assert.equal(ports[0].id, 11);
    assert.equal(ports[0].options.documentId, 'fixture');
    assert.equal(ports[0].options.name, 'invitation');
    assert.equal(ports[0].command, 'start');
    ports[0].receive('ok');
    assert.equal(closed, 1);
    for (const event of ['disconnect', 'deadline', 'delete']) {
      await buttons[1].onclick();
      const port = ports.at(-1);
      assert.equal(port.options.frameId, 0);
      assert.equal(port.command, 'stop');
      const response = { result: report(example), remaining: 100 };
      port.receive(response);
      assert.match(results.items[0].textContent, /2 of 5 starts/);
      assert.equal(closed, 1);
      if (event === 'disconnect') port.lost();
      if (event === 'deadline') timeout();
      if (event === 'delete') {
        await buttons[2].onclick();
        assert.equal(ports.at(-1).command, 'delete');
        ports.at(-1).receive('ok');
      }
      port.receive(response); // a stale delivery must not resurrect cleared results
      assert.equal(results.items.length, 0);
    }
    assert.equal(closed, 2);
  });
}
