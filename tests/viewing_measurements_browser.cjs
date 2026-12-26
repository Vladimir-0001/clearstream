'use strict';
// Real Static shell, all requests answered by sheet_browser on a pipe. Synthetic controls
// and tiny generated media. Emulate only the extension world and the passage of time.
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { execFileSync } = require('node:child_process');
const { channel } = require('node:diagnostics_channel');
const { chrome, launch } = require('./sheet_browser.js');
const source = name => readFileSync(require.resolve('../scripts/viewing/' + name + '.js'), 'utf8');
// sheet_browser serves HTTP. Supply HTTPS shell metadata and one-use test
// invitations in the isolated world only. Keep the installed code unchanged.
const prepare = `((location, crypto) => { ${source('replay')}
  ${source('record').replace("(() => {", "return (() => {")}
})({protocol:'https:', pathname:'/'}, {randomUUID: () => String(++sequence)})`;
// The non-browser CI tier lacks Chromium. The mandatory desktop gate must fail
// without it. A detected browser that fails to launch always fails the test.
const skip = !chrome() && process.env.VIEWING_REQUIRE_CHROME !== '1' && 'no Chrome or Chromium (non-browser tier)';
const deadline = { timeout: 25000, skip };

async function fixture(t, answers = {}) {
  // sheet_browser launches Chrome synchronously, then awaits the pipe handshake
  // before returning its bounded close(). Cover a hang in that handshake too.
  const children = channel('child_process');
  let child, b, closing;
  const remember = event => { child = event.process; };
  const close = () => {
    if (b) return closing ||= b.close();
    if (child?.spawnfile === chrome() && child.spawnargs.includes('--remote-debugging-pipe') &&
        child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
  };
  const watchdog = setTimeout(close, 17000);
  t.after(() => { clearTimeout(watchdog); return close(); });
  let opening;
  children.subscribe(remember);
  try { opening = launch({ answers, args: ['--disable-background-networking'] }); }
  finally { children.unsubscribe(remember); }
  b = await opening;
  await b.open();
  // The test accesses only its own check panel. Never expose the recorder to page scripts.
  const { frameTree } = await b.send('Page.getFrameTree');
  const { executionContextId } = await b.send('Page.createIsolatedWorld',
    { frameId: frameTree.frame.id, worldName: 'disposable' });
  b.isolated = async expression => {
    const result = await b.send('Runtime.evaluate', { expression, contextId: executionContextId, returnByValue: true });
    if (result.exceptionDetails) throw Error('Isolated fixture failed');
    return result.result.value;
  };
  await b.isolated(`let sequence = 0, displayed = null;
    function events() {
      const handlers = new Set();
      return { addListener: f => handlers.add(f), removeListener: f => handlers.delete(f),
        emit: x => handlers.forEach(fn => fn(x)), size: () => handlers.size };
    }
    globalThis.chrome = { runtime: { id: 'fixture', onConnect: events() }, extension: { inIncognitoContext: true } };
    function exchange(name, command) {
      let reply = false;
      const port = { name, onDisconnect: events(), onMessage: events(),
        disconnect() { if (displayed === port) displayed = null; },
        postMessage(value) { reply = value; if (value.result) displayed = port; } };
      chrome.runtime.onConnect.emit(port);
      if (command) port.onMessage.emit(command);
      else port.onDisconnect.emit();
      return reply;
    }
    const attach = Element.prototype.attachShadow;
    Element.prototype.attachShadow = function (options) {
      globalThis.indicator = this;
      return globalThis.panel = attach.call(this, options);
    };
    const now = Date.now;
    let advance = 0;
    Date.now = () => now() + advance;
    undefined`);
  b.prepare = () => b.isolated(prepare);
  b.start = ticket => b.isolated(`exchange(${JSON.stringify(ticket)},'start') === 'ok'`);
  b.arm = async () => b.start(await b.prepare());
  b.stop = () => b.isolated("exchange('stop','stop').result");
  b.remove = () => b.isolated("exchange('delete','delete') === 'ok'");
  b.gone = async () => assert.equal(await b.isolated(
    '!globalThis.viewingActive && !indicator.isConnected && !panel.hasChildNodes() && !displayed && !chrome.runtime.onConnect.size()'), true);
  return b;
}

async function playClip(b, data, timeout = 5000) {
  return b.evaluate(async (clip, limit) => {
    const v = document.querySelector('#player-slot video');
    if (clip) v.src = 'data:video/webm;base64,' + clip;
    let timer;
    try {
      await Promise.race([v.play(), new Promise((_, reject) => {
        timer = setTimeout(() => reject(Error('play deadline')), limit);
      })]);
    } catch (error) {
      v.pause();
      v.removeAttribute('src');
      v.replaceChildren();
      v.load();
      throw error;
    } finally { clearTimeout(timer); }
  }, data, timeout);
}

test('real trusted input, lost release, first advancing video frames, recovery and Next fencing', deadline, async t => {
  const b = await fixture(t);
  const media = execFileSync('ffmpeg', ['-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:r=12:d=12',
    '-c:v', 'libvpx', '-threads', '1', '-g', '12', '-f', 'webm', 'pipe:1'], { timeout: 5000, killSignal: 'SIGKILL' }).toString('base64');
  await b.evaluate(() => {
    const box = document.createElement('div');
    box.style.cssText = 'position:fixed;inset:140px auto auto 40px;z-index:99999';
    box.innerHTML = '<button class="card">SECRET</button><button class="continuity-play">SECRET</button>';
    box.id = 'fixture';
    document.body.append(box);
    box.lastChild.onclick = () => {
      const slot = document.querySelector('#player-slot');
      slot.innerHTML = '<div class="player-stage is-loading"><video muted></video>' +
        '<div class="player-subs"><span>SECRET</span></div><button class="upnext-go">SECRET</button></div>';
      const next = slot.querySelector('button');
      next.style.cssText = 'display:block;position:fixed;top:80px;left:60px;z-index:9999';
      document.querySelector('#player-dialog').showModal();
    };
  });
  const layout = () => b.evaluate(() => JSON.stringify(document.querySelector('#fixture').getBoundingClientRect()));
  const before = await layout();
  assert.equal(await b.arm(), true);
  assert.equal(await b.arm(), false);
  assert.equal(await layout(), before);
  assert.equal(await b.isolated('getComputedStyle(indicator).pointerEvents'), 'none');
  await b.click('#global-q');
  await b.send('Input.insertText', { text: 'SECRET' });
  await b.key('Escape');
  await b.click('#fixture .card');
  const xy = await b.evaluate(() => {
    const { x, y } = document.querySelector('#fixture .continuity-play').getBoundingClientRect();
    return { x: x + 6, y: y + 6 };
  });
  const press = { button: 'left', clickCount: 1, ...xy };
  await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', ...press });
  await b.evaluate(() => { document.querySelector('#fixture').style.top = '300px'; });
  await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...press });
  await b.click('#fixture .continuity-play');
  await b.waitFor(() => document.querySelector('#player-slot video'));
  await playClip(b, media);
  await b.waitFor(() => document.querySelector('#player-slot video').currentTime > 0.7);
  assert.equal(await b.isolated('indicator.matches(":popover-open") && indicator.parentElement.id === "player-dialog"'), true);
  await b.evaluate(() => { document.querySelector('#player-slot video').currentTime = 2; });
  await b.waitFor(() => document.querySelector('#player-slot video').currentTime > 2.7);
  await b.click('#player-slot .upnext-go');
  await b.waitFor(() => document.querySelector('#player-slot video').currentTime > 3.2);
  const result = await b.stop();
  const o = result.observed;
  assert.doesNotMatch(JSON.stringify(result), /SECRET|https?:|data:|fixture|sbx-member/);
  assert.equal(o.counts.search, 1);
  assert.equal(o.counts.open, 1);
  assert.equal(o.counts.lost, 1);
  assert.equal(o.counts.resume, 1);
  assert.equal(o.counts.cue, 1);
  assert.equal(o.counts.next, 1);
  assert.equal(o.outcomes.censored, 1);
  assert.equal(o.noResponse, 1);
  assert.deepEqual(o.frameCoverage, [1, 2]);
  assert.equal(o.seekRecovery.n, 1);
  assert.deepEqual(await b.stop(), result);
  assert.equal(await b.remove(), true);
  await b.gone();
  assert.equal((await b.errors()).length, 0);
});

test('private only, stopped reports erased on identity rewrite, no restore or delayed timer escape', deadline, async t => {
  const b = await fixture(t);
  await b.isolated('chrome.extension.inIncognitoContext = false');
  assert.equal(await b.arm(), false);
  await b.isolated('chrome.extension.inIncognitoContext = true');
  await b.evaluate(() => { document.body.dataset.auth = 'out'; });
  assert.equal(await b.arm(), false);
  await b.evaluate(() => { document.body.dataset.auth = 'in'; });
  for (const stopped of [false, true]) {
    assert.equal(await b.arm(), true);
    if (stopped) await b.stop();
    assert.equal(await b.isolated(`document.querySelector('#menu-username').textContent = 'SECOND';
      exchange('stop','stop')`), false);
    await b.gone();
  }
  for (const event of ['pagehide', 'pageshow', 'offline', 'visibilitychange', 'freeze']) {
    assert.equal(await b.arm(), true);
    await b.isolated(`window.dispatchEvent(new Event('${event}'))`);
    await b.gone();
  }
  assert.equal(await b.arm(), true);
  await b.isolated("document.body.dataset.auth = 'out'; document.body.dataset.auth = 'in'");
  await b.gone();
  for (const stopped of [false, true]) {
    assert.equal(await b.arm(), true);
    if (stopped) await b.stop();
    assert.equal(await b.isolated("advance += 600001; exchange('stop','stop')"), false);
    await b.gone();
  }
  assert.equal(await b.arm(), true);
  assert.equal(await b.isolated("delete chrome.runtime.id; exchange('stop','stop')"), false);
  await b.gone();
  assert.equal((await b.errors()).length, 0);
});

test('fresh port connections on one document, wait and explicit close, cap and Delete', deadline, async t => {
  const b = await fixture(t);
  assert.equal(await b.arm(), true);
  assert.equal(await b.arm(), false);
  await b.evaluate(() => {
    const btn = document.createElement('button');
    btn.className = 'continuity-play';
    btn.id = 'fake-resume';
    btn.textContent = 'Synthetic';
    btn.style.cssText = 'position:fixed;top:240px;left:50px;z-index:99999';
    btn.onclick = () => {
      document.querySelector('#player-slot').innerHTML = '<div class="player-stage is-loading is-preparing"></div>';
      document.querySelector('#player-dialog').showModal();
    };
    document.body.append(btn);
  });
  await b.click('#fake-resume');
  await b.waitFor(() => document.querySelector('#player-dialog[open] .player-stage.is-loading'));
  // The toggle listener and interval both call the guarded scan. Sample the
  // same loading stage twice before Close to catch missing or duplicate waits.
  await b.evaluate(() => {
    const stage = document.querySelector('#player-dialog[open] .player-stage.is-loading');
    for (let i = 0; i < 2; i++) stage.dispatchEvent(new Event('toggle'));
  });
  await b.click('#player-dialog .player-back');
  await b.waitFor(() => !document.querySelector('#player-dialog[open]'));
  const { observed } = await b.stop();
  assert.equal(observed.outcomes.closedBeforeFrame, 1);
  assert.equal(observed.counts.wait, 1);
  assert.equal(await b.remove(), true);
  await b.gone();
  // Exercise the automatic limit with the same code and a shortened fixture cap.
  const capped = prepare.replace('const limit = 512', 'const limit = 3');
  assert.notEqual(capped, prepare);
  assert.equal(await b.start(await b.isolated(capped)), true);
  await b.click('#fake-resume');
  assert.equal(await b.isolated("!indicator.isConnected"), true);
  assert.equal((await b.stop()).observed.outcomes.censored, 1);
  assert.equal(await b.remove(), true);
  await b.gone();
  assert.equal((await b.errors()).length, 0);
});

test('real reconcile between probe and Start, A-B-A, abandoned or disconnected popup', deadline, async t => {
  const b = await fixture(t, { '/api/auth/session?reconcile=1': {
    authenticated: true, username: 'synthetic-second', csrf_token: 'fake-second', admin: false,
  } });
  const ticket = await b.prepare();
  assert.ok(ticket);
  await b.evaluate(() => {
    const c = new BroadcastChannel('clearstream-client-id');
    c.postMessage({ switched: true });
    c.close();
  });
  await b.waitFor(() => document.querySelector('#menu-username').textContent === 'synthetic-second' &&
    document.body.dataset.auth === 'in', { timeout: 3000 });
  assert.equal(await b.start(ticket), false);
  await b.gone();
  await b.evaluate(() => {
    const btn = document.createElement('button');
    btn.className = 'continuity-play';
    btn.style.cssText = 'position:fixed;top:180px;left:120px;z-index:9999';
    btn.textContent = 'fixture';
    document.body.append(btn);
  });
  async function actions() {
    await b.click('#global-q');
    await b.send('Input.insertText', { text: 'synthetic' });
    await b.key('Escape');
    await b.click('.continuity-play');
    await b.click('.continuity-play');
  }
  await actions();
  assert.equal(await b.stop(), undefined);
  const aba = await b.prepare();
  assert.ok(aba);
  assert.equal(await b.isolated(`{
    const marker = document.querySelector('#menu-username');
    marker.textContent = 'third';
    marker.textContent = 'synthetic-second';
    exchange(${JSON.stringify(aba)}, 'start');
  }`), false);
  await b.gone();
  const abandoned = await b.prepare();
  assert.ok(abandoned);
  await b.isolated(`exchange(${JSON.stringify(abandoned)}, null)`);
  await b.gone();
  const late = await b.prepare();
  await b.isolated('advance += 5001');
  assert.equal(await b.start(late), false);
  await b.gone();
  const fresh = await b.prepare();
  assert.equal(await b.start(late), false);
  assert.equal(await b.start(fresh), true);
  await actions();
  const result = await b.stop();
  assert.deepEqual(result.observed.frameCoverage, [0, 2]);
  assert.equal(result.observed.counts.search, 1);
  assert.equal(result.observed.counts.resume, 2);
  assert.equal(await b.isolated('!!displayed && !panel.hasChildNodes() && !indicator.isConnected'), true);
  assert.equal(await b.evaluate(() => {
    const text = '0 of 2 starts showed advancing video';
    getSelection().removeAllRanges();
    const found = window.find(text, false, false, true) || getSelection().toString().includes(text);
    document.execCommand('selectAll');
    return found || [getSelection().toString(), document.body.innerText].some(
      s => s.includes(text) || s.includes('frameCoverage') || s.includes('no matching click'));
  }), false);
  await b.evaluate(() => { document.querySelector('#menu-username').textContent = 'changed'; });
  await b.gone();
});

test('pending media play is cancelled and unloaded by its deadline', deadline, async t => {
  const b = await fixture(t);
  await b.evaluate(() => {
    const v = document.createElement('video');
    v.muted = true;
    v.append(document.createElement('source'));
    document.querySelector('#player-slot').append(v);
  });
  await assert.rejects(playClip(b, null, 200), /play deadline/);
  assert.equal(await b.evaluate(() => {
    const v = document.querySelector('#player-slot video');
    return v.paused && !v.hasAttribute('src') && !v.childElementCount;
  }), true);
});
