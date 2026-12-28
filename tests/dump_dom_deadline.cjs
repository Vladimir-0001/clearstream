'use strict';
// tests/dump_dom.cjs must clean up after a Chrome that never answers: past its own deadline it closes Chrome and
// removes its profile, before the caller's timeout would SIGKILL it (and leave both behind). No browser is needed: a
// stand-in "Chrome" holds the DevTools pipe open and never replies.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { dumpDom } = require('./dump_dom.cjs');

test('a Chrome that never answers is killed and its profile removed, within the caller timeout', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-dump-dom-deadline-'));
  const tmp = path.join(dir, 'tmp');
  fs.mkdirSync(tmp);
  const fake = path.join(dir, 'chrome');
  const pidFile = path.join(dir, 'pid');
  fs.writeFileSync(fake, `#!${process.execPath}\nrequire('node:fs').writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));\nsetInterval(() => {}, 1 << 30);\n`);
  fs.chmodSync(fake, 0o755);
  const saved = process.env.TMPDIR;
  process.env.TMPDIR = tmp; // the helper's profile goes here, so the test can see whether it was removed
  let error;
  try {
    dumpDom(fake, 'about:blank', { timeout: 25000 });
  } catch (e) {
    error = e;
  } finally {
    if (saved === undefined) delete process.env.TMPDIR; else process.env.TMPDIR = saved;
  }
  try {
    assert.ok(error, 'dumpDom fails when Chrome never answers');
    assert.notEqual(error.signal, 'SIGKILL', 'the helper gave up on its own, not killed by the caller timeout');
    assert.match(String(error.stderr), /no answer from Chrome within 10000 ms/);
    const pid = Number(fs.readFileSync(pidFile, 'utf8'));
    assert.throws(() => process.kill(pid, 0), { code: 'ESRCH' }, 'the stand-in Chrome is gone');
    assert.deepEqual(fs.readdirSync(tmp), [], 'the profile directory is removed');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
