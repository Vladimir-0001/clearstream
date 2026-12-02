'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { desktopEntry, linuxExec } = require('../src/lib/autostart');
const { PlaybackTracker } = require('../src/lib/playback');
const { JsonStore } = require('../src/lib/store');

test('autostart entry quotes the program and starts hidden', () => {
  const entry = desktopEntry('/home/a b/Clearstream-0.1.0.AppImage', { hidden: true });
  assert.match(entry, /^Exec="\/home\/a b\/Clearstream-0\.1\.0\.AppImage" --hidden$/m);
  assert.match(desktopEntry('/x/$HOME"q'), /^Exec="\/x\/\\\$HOME\\"q"$/m);
  assert.equal(linuxExec({ APPIMAGE: '/apps/C.AppImage' }, '/tmp/.mount_x/clearstream'), '/apps/C.AppImage');
  assert.equal(linuxExec({}, '/opt/Clearstream/clearstream'), '/opt/Clearstream/clearstream');
});
test('the display lock follows playback in any window', () => {
  const calls = [];
  const t = new PlaybackTracker((on) => calls.push(on));
  t.set(1, true); t.set(2, true); t.set(1, false);
  assert.deepEqual(calls, [true]);
  t.forget(2);
  assert.deepEqual(calls, [true, false]);
  t.set(3, false);
  assert.deepEqual(calls, [true, false]);
});
test('settings file survives a reload and ignores a broken file', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-store-'));
  const file = path.join(dir, 'c.json');
  new JsonStore(file).set('server', 'https://nas.ts.net');
  assert.equal(new JsonStore(file).get('server'), 'https://nas.ts.net');
  fs.writeFileSync(file, '{broken');
  assert.equal(new JsonStore(file, { a: 1 }).get('a'), 1);
  assert.deepEqual(fs.readdirSync(dir), ['c.json']);
  fs.rmSync(dir, { recursive: true });
});
