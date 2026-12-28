// 12-24: the sheet browser (tests/sheet_browser.js) takes its Chrome and profile with it on every exit path, not only
// close() (docs/SANDBOX.md "12-24: the sheet browser cleans up on every exit path"). 54 cs-sheet-browser-* profiles
// (4.2 GB) were left in /tmp: `timeout` and a cancelled `node --test` file send SIGTERM, which killed the file before
// any cleanup ran, and a test that failed before b.close() left Chrome running until such a kill. Fails before: every
// case below but close() kept its profile and left the browser running.
// Needs no Chrome: a fake one (a few lines of node) answers the DevTools pipe.
// Run: node --test tests/sheet_browser_cleanup.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { setImmediate: tick } = require('node:timers/promises');

const HARNESS = path.join(__dirname, 'sheet_browser.js');

// Answers every call on fd 3 with an empty result on fd 4 (and leaves on Browser.close), and writes its pid into the
// profile. It stays up when the pipe closes, so only a kill ends it (a real Chrome's helpers can outlive the pipe too).
// It gives up after a minute so a failed run can't leave it behind for long.
const FAKE = `
const fs = require('node:fs');
const dir = process.argv.find((a) => a.startsWith('--user-data-dir=')).slice('--user-data-dir='.length);
fs.writeFileSync(dir + '/fake.pid', String(process.pid));
fs.appendFileSync(require('node:path').dirname(dir) + '/fake.pids', process.pid + '\\n'); // outlives the profile
const silent = process.env.FAKE_SILENT; // a method it never answers, as a stuck page
let buffer = '';
fs.createReadStream(null, { fd: 3 }).on('data', (chunk) => {
  buffer += chunk;
  let at;
  while ((at = buffer.indexOf('\\0')) >= 0) {
    const { id, method } = JSON.parse(buffer.slice(0, at));
    buffer = buffer.slice(at + 1);
    if (method === silent) continue;
    const result = method === 'Target.createTarget' ? { targetId: 't' } : method === 'Target.attachToTarget' ? { sessionId: 's' } : {};
    fs.writeSync(4, JSON.stringify({ id, result }) + '\\0');
    if (method === 'Browser.close') process.exit(0);
  }
}).on('error', () => {});
setInterval(() => {}, 60000).unref();
setTimeout(() => process.exit(0), 60000);
`;

// The test file's side: launch, say where the profile and the browser are, then end the way `how` says.
const CHILD = `
const fs = require('node:fs');
const { launch } = require(${JSON.stringify(HARNESS)});
(async () => {
  const b = await launch();
  const dir = fs.readdirSync(process.env.TMPDIR).map((n) => process.env.TMPDIR + '/' + n).find((p) => fs.existsSync(p + '/fake.pid'));
  console.log(JSON.stringify({ profile: dir, pid: Number(fs.readFileSync(dir + '/fake.pid', 'utf8')) }));
  const how = process.argv[2];
  // Ends only once the test has seen the browser running (it writes a line, then closes stdin). Ending straight after
  // the line above raced that check: on a busy machine the browser was often gone first (5 of 6 runs red, 12-24).
  if (how !== 'signal') await new Promise((resolve) => process.stdin.once('data', resolve));
  if (how === 'exit') process.exit(3);
  if (how === 'throw') setImmediate(() => { throw new Error('a test failing before close()'); });
  if (how === 'close') await b.close();
  if (how === 'signal') setInterval(() => {}, 60000); // as a test stuck on a page: Chrome's pipes keep it up anyway
})();
`;

// This file's own runner context stays out of the processes it starts: they are plain files (or their own --test runs).
const { NODE_TEST_CONTEXT, ...plain } = process.env;

const gone = (pid) => {
  try { return /^\d+ \(.*\) Z /.test(fs.readFileSync(`/proc/${pid}/stat`, 'utf8')); } catch { return true; }
};

async function run(how, signal) {
  // Our own folder for the fake, the child and its profile; TMPDIR stays short so the profile goes in it.
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 40 ? '/tmp' : os.tmpdir(), 'cs-sbc-'));
  let pid;
  try {
    fs.writeFileSync(path.join(dir, 'chrome'), `#!${process.execPath}\n${FAKE}`, { mode: 0o755 });
    fs.writeFileSync(path.join(dir, 'child.cjs'), CHILD);
    const child = spawn(process.execPath, [path.join(dir, 'child.cjs'), how],
      { stdio: ['pipe', 'pipe', 'pipe'], env: { ...plain, CHROME: path.join(dir, 'chrome'), TMPDIR: dir } });
    let out = '', err = '';
    child.stderr.on('data', (c) => { err += c; });
    const ended = new Promise((resolve) => child.once('exit', (code, sig) => resolve({ code, sig })));
    const seen = await new Promise((resolve, reject) => {
      child.stdout.on('data', (c) => {
        out += c;
        if (out.includes('\n')) resolve(JSON.parse(out.split('\n')[0]));
      });
      ended.then(({ code, sig }) => reject(new Error(`child ended (${sig ?? code}) before launching: ${err}`)));
    });
    pid = seen.pid;
    assert.ok(seen.profile.startsWith(dir + '/cs-sheet-browser-'), seen.profile);
    assert.ok(!gone(pid), 'the fake browser runs while the test does');
    if (signal) child.kill(signal);
    else child.stdin.end('go\n'); // now the child may end the way `how` says
    const end = await ended;
    // SIGKILL went out before the file exited; give the kernel a moment to finish the browser off.
    for (const deadline = Date.now() + 5000; !gone(pid) && Date.now() < deadline;) await tick();
    // Looked at before the finally below clears up after a failed run.
    return { ...end, left: { profile: fs.existsSync(seen.profile), browser: !gone(pid) }, err };
  } finally {
    if (pid && !gone(pid)) { try { process.kill(pid, 'SIGKILL'); } catch {} }
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test('close() removes the profile and ends the browser (as before)', async () => {
  const r = await run('close');
  assert.deepEqual(r.left, { profile: false, browser: false });
  assert.equal(r.code, 0, r.err);
});

for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
  test(`${signal} (timeout, a cancelled test file) removes the profile, ends the browser and still ends the file by it`, async () => {
    const r = await run('signal', signal);
    assert.deepEqual(r.left, { profile: false, browser: false });
    assert.equal(r.sig, signal, 'the file still dies of the signal, so its runner sees why');
  });
}

test('process.exit() without close() (--test-force-exit) removes the profile and ends the browser', async () => {
  const r = await run('exit');
  assert.deepEqual(r.left, { profile: false, browser: false });
  assert.equal(r.code, 3);
});

test('an uncaught error before close() removes the profile and ends the browser', async () => {
  const r = await run('throw');
  assert.deepEqual(r.left, { profile: false, browser: false });
  assert.equal(r.code, 1);
  assert.match(r.err, /a test failing before close\(\)/);
});

// 12-28: a stuck file ends red with a reason (docs/SANDBOX.md "12-28: a stuck sheet-browser file ends red"). Seven
// tv-web files sat in ep_poll with Chrome alive for up to 48 min: a CDP call nobody answered had no time limit, and a
// test that never reached its finally left Chrome's pipes holding the file up. Fails before: each case below ran
// until its 20 s kill (a Promise that never settles, a file that never exits).
const STUCK = `
// How it sticks comes in the environment: node --test reads every argument after the file as another file.
const { test } = require('node:test');
const { launch } = require(${JSON.stringify(HARNESS)});
test('stuck', async () => {
  const b = await launch();
  try {
    if (process.env.STUCK_HOW === 'call') await b.evaluate('1'); // the fake never answers Runtime.evaluate
    else await new Promise(() => {});                       // stuck outside any CDP call
  } finally { await b.close(); }
});
`;

async function stuck(how, { args = [], env = {} } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 40 ? '/tmp' : os.tmpdir(), 'cs-sbc-'));
  const started = Date.now();
  let child;
  try {
    fs.writeFileSync(path.join(dir, 'chrome'), `#!${process.execPath}\n${FAKE}`, { mode: 0o755 });
    fs.writeFileSync(path.join(dir, 'stuck.cjs'), STUCK);
    child = spawn(process.execPath, [...args, path.join(dir, 'stuck.cjs')], { detached: true, stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...plain, CHROME: path.join(dir, 'chrome'), TMPDIR: dir, FAKE_SILENT: 'Runtime.evaluate', STUCK_HOW: how, ...env } });
    let out = '';
    child.stdout.on('data', (c) => { out += c; });
    child.stderr.on('data', (c) => { out += c; });
    const end = await new Promise((resolve) => {
      const kill = setTimeout(() => { try { process.kill(-child.pid, 'SIGKILL'); } catch {} }, 20000);
      child.once('exit', (code, sig) => { clearTimeout(kill); resolve({ code, sig }); });
    });
    const pids = fs.existsSync(path.join(dir, 'fake.pids')) ? fs.readFileSync(path.join(dir, 'fake.pids'), 'utf8').split('\n').filter(Boolean).map(Number) : [];
    for (const deadline = Date.now() + 5000; pids.some((p) => !gone(p)) && Date.now() < deadline;) await tick();
    const profiles = fs.readdirSync(dir).filter((n) => n.startsWith('cs-sheet-browser-'));
    return { ...end, secs: (Date.now() - started) / 1000, out, launched: pids.length, left: { profiles, browsers: pids.filter((p) => !gone(p)) } };
  } finally {
    try { process.kill(-child.pid, 'SIGKILL'); } catch {}
    for (const p of fs.existsSync(path.join(dir, 'fake.pids')) ? fs.readFileSync(path.join(dir, 'fake.pids'), 'utf8').split('\n').filter(Boolean) : []) {
      try { process.kill(Number(p), 'SIGKILL'); } catch {}
    }
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test('a CDP call Chrome never answers fails the test, naming the call, and the browser closes', async () => {
  const r = await stuck('call', { args: ['--test', '--test-reporter=spec'], env: { SB_CDP_LIMIT_MS: '1500' } });
  assert.equal(r.launched, 1, r.out);
  assert.match(r.out, /Chrome didn't answer Runtime\.evaluate in 1\.5 s/);
  assert.equal(r.code, 1, r.out);
  assert.deepEqual(r.left, { profiles: [], browsers: [] });
  assert.ok(r.secs < 15, `ended after ${r.secs} s`);
});

test('a test that timed out (--test-timeout) no longer holds the file up: it ends red and its browser goes', async () => {
  const r = await stuck('await', { args: ['--test', '--test-reporter=spec', '--test-timeout=1500'] });
  assert.equal(r.launched, 1, r.out);
  assert.match(r.out, /timed out after 1500ms/);
  assert.match(r.out, /sheet_browser: 1 browser\(s\) still open after the file's tests/);
  assert.equal(r.code, 1, r.out);
  assert.deepEqual(r.left, { profiles: [], browsers: [] });
  assert.ok(r.secs < 15, `ended after ${r.secs} s`);
});

test('a file stuck past SB_FILE_LIMIT_MS with Chrome open ends red, saying so, and its browser goes', async () => {
  const r = await stuck('await', { env: { SB_FILE_LIMIT_MS: '1500' } });
  assert.equal(r.launched, 1, r.out);
  assert.match(r.out, /sheet_browser: this file still had Chrome open 1\.5 s after its first launch \(waiting for: no CDP call\)/);
  assert.equal(r.code, 1, r.out);
  assert.deepEqual(r.left, { profiles: [], browsers: [] });
  assert.ok(r.secs < 15, `ended after ${r.secs} s`);
});
