'use strict';
// Shared by the rendered web and TV player gates. Hold the pause request across Back,
// then let that older write succeed while the exit save has no network.
const { test } = require('node:test');
const assert = require('node:assert/strict');

async function seekWhileLoading(b, stored = true) {
  await b.evaluate(() => {
    // The second soundtrack requires a new stream. Hold it while seeking back outside the buffered range.
    document.querySelector('[role=menu][aria-label="Audio track"]').lastElementChild.click();
    const bar = document.querySelector('.player-seek');
    bar.max = 1320;
    bar.value = 100;
    bar.dispatchEvent(new Event('change'));
  });
  if (stored) await b.waitFor(() => JSON.parse(localStorage.getItem(exitTest.key))?.position === 100, { what: 'seek target saved before Back' });
}

module.exports = function exitSaveTests({ open, tv = false, skip, screen = 'TV' }) {
  deliveryMatrix({ open, tv, screen, skip });
  restoreRaces({ open, tv, screen, skip });
  const cases = ['reconnect', 'account change', 'another tab', 'blocked storage', 'quick confirmation', 'fast clock'];
  cases.push(...(tv ? ['double reconnect', 'queued replacement', 'late 401', 'retry 404'] : ['seek in flight']));
  for (const scenario of cases) {
    test(`Back on ${screen} with a pending save: ${scenario}`, { skip, timeout: 30000 }, async () => {
      const b = await open(scenario);
      try {
        await b.evaluate((scenario, tv) => {
          const video = document.querySelector('video');
          video.pause();
          const original = fetch;
          const key = tv ? 'cs-tv:resume:viewer:11' : 'clearstream:resume:sbx-member:42';
          const state = window.exitTest = { key, requests: [], online: scenario === 'quick confirmation' };
          window.fetch = (url, opts) => {
            if (url === '/api/auth/logout') return Promise.resolve(new Response('{}'));
            if (scenario === 'seek in flight' && url.startsWith('/api/media/42/hls')) return new Promise(() => {});
            if (state.online && scenario === 'fast clock' && /^\/api\/playback\/\d+$/.test(url) && opts?.method !== 'PUT') {
              return Promise.resolve(Response.json({ server_time: Date.now() / 1000 - 300, updated_at: state.remote, position: 70 }));
            }
            if (opts?.method !== 'PUT' || !/^\/api\/playback\/\d+$/.test(url)) return original(url, opts);
            state.requests.push(JSON.parse(opts.body));
            if (state.online && scenario === 'retry 404') return Promise.resolve(new Response('{}', { status: 404 }));
            if (state.online && !state.finish && ['double reconnect', 'queued replacement', 'late 401'].includes(scenario)) {
              return new Promise(resolve => {
                state.finish = () => resolve(new Response('{}', { status: scenario === 'late 401' ? 401 : 503 }));
              });
            }
            if (scenario === 'reconnect' && state.requests.length === 1) {
              return new Promise(resolve => { state.release = () => resolve(new Response('{}')); });
            }
            return state.online ? Promise.resolve(new Response('{}')) : Promise.reject(new TypeError('offline'));
          };
          if (scenario === 'blocked storage') {
            const write = Storage.prototype.setItem;
            Storage.prototype.setItem = function (k, v) {
              if (k === key) throw new DOMException('Storage full', 'QuotaExceededError');
              return write.call(this, k, v);
            };
          }
          // Position the stalled TV fixture or the two-second web clip without a real seek.
          Object.defineProperty(video, 'duration', { configurable: true, value: 1320 });
          Object.defineProperty(video, 'currentTime', { configurable: true, get: () => state.at });
          state.at = scenario === 'seek in flight' ? 544 : 31;
        }, scenario, tv);
        // The TV fixture stalls before its first frame. The player accepts a pause
        // checkpoint once it knows the timeline, even when Chrome denies autoplay.
        await b.waitFor(() => {
          if (!exitTest.requests.length) document.querySelector('video').dispatchEvent(new Event('pause'));
          return exitTest.requests.length;
        }, { what: 'pause checkpoint' });
        const shown = () => [...document.querySelectorAll('#toasts .toast, .toast.show')].some(el =>
          el.innerText.includes('Saved on this device') && el.getBoundingClientRect().width > 0);
        assert.equal(await b.evaluate(shown), false, 'nothing over the picture');
        const seek = scenario === 'seek in flight';
        if (seek) {
          await seekWhileLoading(b);
        } else await b.evaluate(() => { exitTest.at = 49; });
        await b.key('Escape');
        await b.waitFor(() => !document.querySelector('#player-dialog[open], #player-slot video') && !window.__tvHarness?.player.active);
        await b.evaluate(() => {
          exitTest.release?.();
          exitTest.closed = performance.now();
          exitTest.focus = () => {
            const el = document.querySelector('.is-focus') || document.activeElement;
            return el.getAttribute('aria-label') || el.id || el.tagName;
          };
        });
        await b.waitFor(at => exitTest.requests.some(r => r.position === at), { what: 'the exit save' }, seek ? 100 : 49);
        if (scenario === 'quick confirmation' || scenario === 'blocked storage') {
          await b.waitFor(() => performance.now() - exitTest.closed > 1000, { what: 'the notice grace period' });
          assert.equal(await b.evaluate(shown), false);
        } else {
          if (tv) await b.waitFor(() => document.querySelector('.is-focus')?.getBoundingClientRect().width);
          const focus = await b.evaluate(() => exitTest.focus());
          await b.waitFor(shown, { timeout: 3000, what: 'local-only notice after Back' });
          assert.equal(await b.evaluate(() => exitTest.focus()), focus, 'notice leaves focus where Back put it');
          const before = await b.evaluate(() => JSON.parse(localStorage.getItem(exitTest.key)));
          assert.equal(before.position, seek ? 100 : 49, 'older confirmation left the exit point alone');
          if (scenario === 'another tab') {
            await b.evaluate(() => {
              const key = exitTest.key, oldValue = localStorage.getItem(key);
              const cp = JSON.parse(oldValue);
              const newValue = JSON.stringify({ ...cp, position: 62, updated_at: cp.updated_at + 1 });
              localStorage.setItem(key, newValue);
              dispatchEvent(new StorageEvent('storage', { key, oldValue, newValue }));
            });
          }
          if (scenario === 'account change') {
            await b.evaluate(() => {
              if (window.__tvHarness) window.__tvHarness.account({ username: 'other', csrf_token: 'other' });
              else document.querySelector('#settings-signout').click();
            });
            await b.waitFor(() => !document.querySelector('.toast.show, #toasts .toast'));
          }
          if (scenario === 'fast clock') await b.evaluate(() => {
            // The first progress GET failed. This screen is 5 min fast. Another screen watches a minute later.
            const now = Date.now;
            exitTest.remote = now() / 1000 - 300 + 60;
            Date.now = () => now() + 120000;
          });
          const count = await b.evaluate(() => {
            const n = exitTest.requests.length;
            exitTest.online = true;
            dispatchEvent(new Event('online'));
            return n;
          });
          if (['double reconnect', 'queued replacement', 'late 401'].includes(scenario)) {
            await b.waitFor(() => !!exitTest.finish, { what: 'retry started' });
            await b.evaluate((scenario) => {
              dispatchEvent(new Event('online'));
              if (scenario === 'late 401') window.__tvHarness.account({ username: 'other', csrf_token: 'other', subtitle_look: 'l-box' });
              if (scenario === 'queued replacement') {
                const point = JSON.parse(localStorage.getItem(exitTest.key));
                localStorage.setItem(exitTest.key, JSON.stringify({ ...point, position: 77 }));
              }
              exitTest.finish();
            }, scenario);
            await b.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
            if (scenario === 'late 401') {
              assert.equal(await b.evaluate(() => document.documentElement.dataset.sub), 'l-box', 'new viewer stays signed in');
              assert.equal(await b.evaluate(() => exitTest.requests.length), count + 1, 'no retry as the new viewer');
            } else if (scenario === 'queued replacement') {
              assert.equal(await b.evaluate(() => exitTest.requests.length), count + 1, 'recheck storage before sending');
              assert.equal(await b.evaluate(() => JSON.parse(localStorage.getItem(exitTest.key)).position), 77);
            } else {
              assert.equal(await b.evaluate(() => exitTest.requests.length), count + 2, 'second reconnect retries after 503');
              assert.equal(await b.evaluate(() => localStorage.getItem(exitTest.key)), null);
            }
          } else if (scenario === 'retry 404') {
            await b.evaluate(() => dispatchEvent(new Event('online')));
            assert.equal(await b.evaluate(() => exitTest.requests.length), count + 1, 'no more retries for a missing file');
            assert.equal(await b.evaluate(() => localStorage.getItem(exitTest.key)), null);
          } else if (scenario === 'fast clock') {
            await b.waitFor(() => !localStorage.getItem(exitTest.key), { what: 'reconciled checkpoint' });
            const diff = await b.evaluate(() => exitTest.requests.slice(-1)[0].observed_at - exitTest.remote);
            assert.ok(Math.abs(diff + 60) < 5, 'save must precede the other screen by one minute, got ' + diff + ' s');
          } else if (scenario === 'reconnect' || seek) {
            await b.waitFor(() => !localStorage.getItem(exitTest.key), { what: 'confirmation clears the checkpoint' });
            // #110 (docs/EPISODES.md "#110: Go back to where I fell asleep"): the TV player names its last press with
            // every save. Back is that press, just before the exit point (0 s), and this player was opened by hand, so
            // no episode played on by itself (chain 0, no question asked). The web player sends no such field.
            const want = { position: before.position, duration: before.duration, observed_at: before.updated_at };
            if (tv) want.awake = { ago: 0, chain: 0 };
            assert.deepEqual(await b.evaluate(() => exitTest.requests.at(-1)), want);
          } else {
            assert.equal(await b.evaluate(() => exitTest.requests.length), count, 'no retry for a superseded point or another viewer');
            if (scenario === 'another tab') assert.equal(await b.evaluate(() => JSON.parse(localStorage.getItem(exitTest.key)).position), 62);
          }
          assert.equal(await b.evaluate(shown), false);
        }
        assert.deepEqual(await b.errors(), [], 'no exceptions, rejections or console errors');
      } finally {
        await b.close();
      }
    });
  }

  const races = tv ? ['deferred pause after reconnect', 'blocked storage', 'next episode', 'replaced session']
    : ['reconnect before Back during seek', 'blocked storage', 'pagehide'];
  const paths = races.map(race => ({ race, skew: 300 }));
  // With a reliable first reading, the final keepalive can go straight out without another GET.
  for (const race of ['blocked storage', tv ? 'next episode' : 'pagehide']) paths.push({ race, skew: 0 });
  for (const { race, skew } of paths) test(`${skew ? 'Fast' : 'Known'} clock on ${screen}: ${race}`, { skip, timeout: 30000 }, async () => {
    const blocked = race === 'blocked storage' || race === 'replaced session';
    const next = race === 'next episode';
    const b = await open(skew ? 'fast clock' : 'seek in flight');
    try {
      await b.evaluate((tv, blocked) => {
        const video = document.querySelector('video');
        video.pause();
        const key = tv ? 'cs-tv:resume:viewer:11' : 'clearstream:resume:sbx-member:42';
        const t = window.exitTest = { key, at: tv ? 31 : 544, writes: [], offline: [] };
        Object.defineProperty(video, 'duration', { configurable: true, value: 1320 });
        Object.defineProperty(video, 'currentTime', { configurable: true, get: () => t.at });
        if (blocked) {
          const write = Storage.prototype.setItem;
          Storage.prototype.setItem = function (k, v) {
            if (k === key) throw new DOMException('Storage full', 'QuotaExceededError');
            return write.call(this, k, v);
          };
        }
        const original = fetch;
        window.fetch = (url, opts) => {
          if (!tv && url.startsWith('/api/media/42/hls')) return new Promise(() => {});
          if (url !== (tv ? '/api/playback/11' : '/api/playback/42')) return original(url, opts);
          if (!t.remote) {
            if (opts?.method === 'PUT') {
              t.offline.push(JSON.parse(opts.body).position);
              if (tv && !t.release) return new Promise(resolve => {
                t.release = () => resolve(new Response('{}', { status: 503 }));
              });
            }
            return Promise.resolve(new Response('{}', { status: 503 }));
          }
          if (opts?.method !== 'PUT') {
            t.reads = (t.reads || 0) + 1;
            return Promise.resolve(Response.json({ ...t.remote, server_time: t.now() }));
          }
          const point = JSON.parse(opts.body);
          t.writes.push(point);
          // The server clamps future times at arrival, then accepts the newest observation.
          const stamp = Math.min(point.observed_at, t.now());
          if (stamp >= t.remote.updated_at) t.remote = { position: point.position, updated_at: stamp };
          return Promise.resolve(new Response(null, { status: 204 }));
        };
      }, tv, blocked);
      await b.waitFor(() => {
        if (!exitTest.offline.length) document.querySelector('video').dispatchEvent(new Event('pause'));
        return exitTest.offline.length;
      }, { what: 'pause PUT' });
      if (tv) {
        await b.evaluate(next => { exitTest.at = next ? 1295.5 : 149; }, next);
        if (next) {
          await b.evaluate(() => document.querySelector('.osd-btn.next').click());
          await b.waitFor(() => JSON.parse(localStorage.getItem(exitTest.key))?.position === 1320, { what: 'completion before episode 2' });
        } else {
          await b.key('Escape');
          await b.waitFor(() => !window.__tvHarness.player.active);
        }
      } else {
        await seekWhileLoading(b, !blocked);
        await b.waitFor(() => exitTest.offline.includes(100), { what: 'failed seek PUT' });
      }
      await b.evaluate(skew => {
        const now = Date.now;
        exitTest.remote = { position: 77, updated_at: now() / 1000 - skew + 60 };
        Date.now = () => now() + 120000;
        exitTest.now = () => Date.now() / 1000 - skew;
        dispatchEvent(new Event('online'));
      }, skew);
      if (tv) {
        if (!blocked && !next) await b.waitFor(() => !localStorage.getItem(exitTest.key), { what: 'exit retry accepted before releasing pause' });
        if (race === 'replaced session') await b.evaluate(() => {
          window.__tvHarness.account({ username: 'other', csrf_token: 'other' });
          window.__tvHarness.account({ username: 'viewer', csrf_token: 'fresh' });
        });
        await b.evaluate(() => exitTest.release());
      } else if (race === 'pagehide') await b.evaluate(() => dispatchEvent(new PageTransitionEvent('pagehide')));
      else await b.key('Escape');
      await b.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const result = await b.evaluate(() => ({
        remote: exitTest.remote.position, local: localStorage.getItem(exitTest.key), reads: exitTest.reads || 0,
        writes: exitTest.writes.map(w => [w.position, Math.round(w.observed_at - exitTest.remote.updated_at)]),
      }));
      assert.deepEqual(await b.errors(), [], 'no exceptions, rejections or console errors');
      if (race === 'replaced session') return assert.deepEqual(result.writes, [], 'no delayed write for a replaced session');
      assert.equal(result.remote, 77, JSON.stringify(result));
      assert.equal(result.reads, skew ? 1 : 0, 'read the server clock only when needed');
      assert.deepEqual(result.writes.map(w => w[0]), [next ? 1320 : tv ? 149 : 100], 'only the last point was retried');
      assert.equal(result.local, null);
      assert.ok(Math.abs(result.writes[0][1] + 60) < 5, JSON.stringify(result));
    } finally {
      await b.close();
    }
  });
};

// Exact wire sequences. Hold one request across a lifecycle boundary and inspect both
// sides of its settlement, so two concurrent requests cannot pass as a later retry.
function deliveryMatrix({ open, tv, screen, skip }) {
  const rows = tv ? [
    { name: 'return to 31 during a held 149', backtrack: true, hold: 2, end: 31, online: true, want: [31, 149, 31] },
    { name: 'title during clock read, pause settles first', clock: 'pause', hold: 1, release: 503, want: [31, 149] },
    { name: 'title during clock read, clock settles first', clock: 'clock', hold: 1, release: 503, want: [31, 149] },
    { name: 'new title before pause fails', hold: 1, release: 503, switchTitle: true, want: [31, 149] },
    { name: 'Back at a held pause', hold: 1, end: 31, want: [31] },
    { name: 'online at a held pause', hold: 1, end: 31, online: true, want: [31] },
    { name: 'online during exit', hold: 2, online: true, want: [31, 149] },
  ] : [
    { name: 'Back at a held pause', hold: 1, end: 31, want: [31] },
    { name: 'Back at a failed pause without storage', blocked: true, hold: 1, release: 503, end: 31, want: [31, 31] },
    { name: 'restore replaced by a different viewer', restore: 'seek', other: true, want: [] },
    { name: 'restore during reconnect clock read', rotate: 'read', status: 503, want: [31, 149, 149] },
    { name: 'seek and Back during restore', restore: 'seek', want: [155] },
    { name: 'seek and Back during restore without storage', restore: 'seek', blocked: true, want: [155] },
    { name: 'stale exit 403 before restore reply', rotate: 'put', hold: 2, want: [31, 149, 149] },
    { name: 'stale exit 403 after restore reply', rotate: 'session', hold: 2, want: [31, 149, 149] },
    { name: 'stale reconnect 403 during restore', rotate: 'retry', status: 503, hold: 3, want: [31, 149, 149, 149] },
    { name: 'restored session', restore: true, want: [31, 155] },
    { name: 'restored session without storage', restore: true, blocked: true, want: [31, 155] },
    { name: 'missing title on first exit', status: 404, want: [31, 149] },
    { name: 'online twice after rate limit', status: 429, hold: 3, online: true, want: [31, 149, 149] },
    { name: 'online twice while retry fails', status: 503, hold: 3, release: 503, online: true, want: [31, 149, 149, 149] },
    { name: 'online during exit', hold: 2, online: true, want: [31, 149] },
  ];
  for (const row of rows) test(`Delivery matrix on ${screen}: ${row.name}`, { skip, timeout: 30000 }, async () => {
    const b = await open(row.clock || row.rotate === 'read' ? 'fast clock' : undefined);
    try {
      await b.evaluate(async (tv, row) => {
        const v = document.querySelector('video');
        if (!v.paused) await new Promise(resolve => {
          v.addEventListener('pause', resolve, { once: true });
          v.pause();
        });
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const key = tv ? 'cs-tv:resume:viewer:11' : 'clearstream:resume:sbx-member:42';
        const t = window.delivery = { key, at: 31, writes: [], fresh: [], reads: 0 };
        t.restore = () => dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
        t.online = () => dispatchEvent(new Event('online'));
        t.switchTitle = () => {
          const h = window.__tvHarness, group = h.lib.byMedia[12];
          h.player.open({ media: group.files[1].media, group });
        };
        Object.defineProperty(v, 'duration', { configurable: true, value: 1320 });
        Object.defineProperty(v, 'currentTime', { configurable: true, get: () => t.at });
        if (row.blocked) {
          const write = Storage.prototype.setItem;
          Storage.prototype.setItem = function (k, value) {
            if (k === key) throw new DOMException('Storage full', 'QuotaExceededError');
            return write.call(this, k, value);
          };
        }
        const original = fetch;
        window.fetch = async (url, opts) => {
          if ((row.restore || row.rotate) && url === '/api/auth/session') {
            if (row.restore === 'seek' || row.rotate) await new Promise(resolve => { t.session = resolve; });
            return Response.json({ authenticated: true, username: row.other ? 'other' : 'sbx-member', csrf_token: 'fresh', subtitle_look: 'l-box' });
          }
          if (url !== (tv ? '/api/playback/11' : '/api/playback/42')) return original(url, opts);
          if (opts?.method !== 'PUT') {
            if (!row.clock && row.rotate !== 'read') return original(url, opts);
            if (++t.reads === 1) await new Promise(resolve => { t.clock = resolve; });
            return Response.json({ server_time: Date.now() / 1000 - 300 });
          }
          const point = JSON.parse(opts.body);
          const n = t.writes.push(point.position);
          if (n === 1) t.firstStamp = point.observed_at;
          const fresh = new Headers(opts.headers).get('X-CSRF-Token') === 'fresh';
          t.fresh.push(fresh);
          if (n === row.hold) await new Promise(resolve => { t.release = resolve; });
          if (!fresh && (row.restore || (row.rotate && n >= row.hold))) {
            return Response.json({ detail: 'Missing or invalid CSRF token' }, { status: 403 });
          }
          return new Response(null, { status: (n === row.hold ? row.release : n === 2 && row.status) || 204 });
        };
        if (row.restore) t.restore();
      }, tv, row);
      if (row.restore === true) await b.waitFor(() => document.documentElement.dataset.sub === 'l-box');
      await b.evaluate(restore => {
        if (restore) delivery.at = 155;
        document.querySelector('video').dispatchEvent(new Event(restore === 'seek' ? 'seeked' : 'pause'));
      }, row.restore);
      const settle = () => b.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      await settle();
      if (row.backtrack) await b.evaluate(() => {
        delivery.at = 149;
        document.querySelector('video').dispatchEvent(new Event('pause'));
      });
      if (!row.restore) await b.evaluate(at => { delivery.at = at; }, row.end || 149);
      await b.key('Escape');
      await b.waitFor(() => !document.querySelector('#player-dialog[open], #player-slot video') && !window.__tvHarness?.player.active);
      await settle();
      if (row.switchTitle) await b.evaluate(() => delivery.switchTitle());
      if (row.clock) {
        await b.evaluate(() => delivery.online());
        await b.waitFor(() => !!delivery.clock);
        await b.evaluate(() => delivery.switchTitle());
      }
      if (row.rotate) {
        if (row.rotate === 'retry' || row.rotate === 'read') await b.evaluate(() => delivery.online());
        await b.waitFor(() => !!(delivery.release || delivery.clock));
        await b.evaluate(() => delivery.restore());
        if (row.rotate === 'read') await b.evaluate(() => delivery.clock());
      }
      if (row.status === 404) await b.evaluate(() => new Promise(resolve => setTimeout(resolve, 950)));
      const before = await b.evaluate(row => {
        const shown = document.body.innerText.includes('Saved on this device');
        if (row.online) dispatchEvent(new Event('online'));
        if (row.online || row.status === 404 || row.switchTitle) dispatchEvent(new Event('online'));
        return shown;
      }, row);
      await settle();
      const held = await b.evaluate(() => delivery.writes);
      if (tv && row.end === 31 && !row.backtrack) {
        const same = await b.evaluate(() => JSON.parse(localStorage.getItem(delivery.key))?.updated_at === delivery.firstStamp);
        assert.equal(same, true, 'Back joins the exact pending observation, including its timestamp');
      }
      const readFirst = row.clock === 'clock' || row.rotate === 'session';
      const finishRead = () => b.evaluate(() => { delivery.session?.(); delivery.clock?.(); });
      if (readFirst) await finishRead();
      else await b.evaluate(() => delivery.release?.());
      await settle();
      const during = await b.evaluate(() => JSON.parse(localStorage.getItem(delivery.key))?.position ?? null);
      if (readFirst) await b.evaluate(() => delivery.release());
      else await finishRead();
      await settle();
      const result = await b.evaluate(() => ({ writes: delivery.writes, local: localStorage.getItem(delivery.key), fresh: delivery.fresh, reads: delivery.reads }));
      assert.deepEqual(await b.errors(), [], 'no page or console errors');
      if (row.restore === 'seek') assert.deepEqual(held, [], 'no old-token PUT during restore');
      if (row.rotate === 'read') assert.deepEqual(held, [31, 149], 'clock ready, token still pending');
      if (row.hold && !row.backtrack) assert.deepEqual(held, row.want.slice(0, row.hold), 'before release');
      assert.deepEqual(result.writes, row.want, 'all PUT positions');
      if (row.other) return assert.equal(JSON.parse(result.local).position, 155, 'no acknowledgement by a different viewer');
      if (row.restore) assert.ok(result.fresh.every(Boolean), 'every restored write used the fresh token');
      if (row.rotate) assert.deepEqual(result.fresh, [...Array(row.want.length - 1).fill(false), true], 'retry once as the same viewer');
      if (row.clock) assert.equal(result.reads, 1, 'one shared clock read');
      if (row.rotate || (row.restore === 'seek' && !row.blocked) || row.clock === 'pause')
        assert.equal(during, row.want.at(-1), 'keep the point until confirmed');
      assert.equal(before, false, 'no local-only notice');
      assert.equal(result.local, null, 'no stale checkpoint');
    } finally { await b.close(); }
  });
}

// A restored page can have three independent waits: a new session, an old PUT,
// and a server clock. Record the NAS's accepted position as well as the wire order.
function restoreRaces({ open, screen, skip, tv }) {
  const rows = tv ? [
    { name: 'invalid CSRF on exit' },
    { name: 'invalid CSRF on a fast clock', skew: true },
    { name: 'invalid CSRF twice', twice: true },
    { name: 'switch account during token refresh', switchUser: true },
    { name: 'switch title during token refresh', switchTitle: true },
    { name: 'another viewer in the session reply', other: true },
  ] : [
    { name: 'fast clock during restore', skew: true },
    { name: 'fast clock during restore without storage', skew: true, blocked: true },
    { name: 'fast clock on a rejected PUT', skew: true, stale: 'held' },
    { name: 'superseded restore rejects last', overlap: true },
    { name: 'superseded restore without storage', overlap: true, blocked: true },
    { name: '403 settled before restore', stale: 'early' },
    { name: '403 settled before restore on a fast clock', stale: 'early', skew: true },
    // The lead's d32 question: the phone clock jumps 2 min either way during a long pause, then it comes back.
    { name: 'phone clock 2 min ahead after a long pause', pause: 1200, jump: 120 },
    { name: 'phone clock 2 min behind after a long pause', pause: 1200, jump: -120 },
  ];
  // Each phone row twice: another screen's place older than this pause never moves the person; one saved during the
  // pause (bugfinder #237) moves a player that comes back while open, and the save that follows keeps it; with no return,
  // the place there stays. The fake server is legal: a place there carries its own time, never later than the server's
  // now, and a save stamped before the place there is ignored. TV rows: the TV's own place moves after the pause (149),
  // so only an older place there is a fair question for them.
  const both = rows.flatMap(row => (tv ? ['older'] : ['older', 'newer'])
    .map(there => ({ ...row, there, name: `${row.name}, ${there} place there` })));
  for (const row of both) test(`Restore race on ${screen}: ${row.name}`, { skip, timeout: 30000 }, async () => {
    const b = await open(row.skew ? 'fast clock' : undefined);
    const settle = () => b.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    try {
      await b.evaluate(async (row, tv) => {
        const v = document.querySelector('video');
        if (!v.paused) await new Promise(resolve => {
          v.addEventListener('pause', resolve, { once: true });
          v.pause();
        });
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const key = tv ? 'cs-tv:resume:viewer:11' : 'clearstream:resume:sbx-member:42';
        const t = window.restoreTest = { key, at: tv ? 31 : 155, sessions: [], puts: [], reads: 0, seeks: [] };
        const real = Date.now;
        let shift = 0, jump = 0; // seconds the phone's clock moved on; of that, the jump the server never saw
        Date.now = () => real() + shift * 1000;
        t.now = () => Date.now() / 1000 - (row.skew ? 300 : 0) - jump; // the server's clock
        t.advance = () => { shift = Math.max(shift, 120); };
        t.restore = () => dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
        // The pause is this screen's own save of its place (a checkpoint at 155 on the phone), as on a real player.
        shift += 2;
        const paused = t.paused = t.now(), pause = row.pause ?? 60;
        t.place = { position: t.at, updated_at: paused - 120 }; // this screen's own last save
        t.pending = [{ position: 77, updated_at: row.there === 'newer' ? paused + pause / 2 : paused - 60 }];
        t.server = () => {
          while (t.pending.length && t.pending[0].updated_at <= t.now()) {
            const write = t.pending.shift();
            if (write.updated_at >= t.place.updated_at) t.place = write;
          }
          return t.place;
        };
        Object.defineProperty(v, 'duration', { configurable: true, value: 1320 });
        Object.defineProperty(v, 'currentTime', { configurable: true, get: () => t.at,
          set: x => { t.seeks.push(x); t.at = x; } });
        if (row.blocked) {
          const write = Storage.prototype.setItem;
          Storage.prototype.setItem = function (k, value) {
            if (k === key) throw new DOMException('Storage full', 'QuotaExceededError');
            return write.call(this, k, value);
          };
        }
        const original = fetch;
        window.fetch = async (url, opts) => {
          if (url === '/api/auth/session') {
            const status = await new Promise(resolve => t.sessions.push(resolve));
            return Response.json({ authenticated: true, username: row.other ? 'other' : tv ? 'viewer' : 'sbx-member',
              csrf_token: 'fresh', subtitle_look: 'l-box' }, { status });
          }
          if (url !== (tv ? '/api/playback/11' : '/api/playback/42')) return original(url, opts);
          if (opts?.method !== 'PUT') {
            t.reads++;
            return Response.json({ ...t.server(), server_time: t.now() });
          }
          const point = JSON.parse(opts.body);
          const fresh = new Headers(opts.headers).get('X-CSRF-Token') === 'fresh';
          t.puts.push([point.position, fresh]);
          if (point.position !== 31 && (!fresh || row.twice)) {
            if (row.stale === 'held') await new Promise(resolve => { t.release = resolve; });
            return Response.json({ detail: 'Missing or invalid CSRF token' }, { status: 403 });
          }
          if (fresh) {
            t.server();
            t.observed = point.observed_at - t.paused;
            const stamp = Math.min(point.observed_at, t.now());
            if (stamp >= t.place.updated_at) t.place = { position: point.position, updated_at: stamp };
          }
          return new Response(null, { status: 204 });
        };
        v.dispatchEvent(new Event('pause'));
        shift += pause; // the pause, on both clocks
        shift += row.jump ?? 0, jump += row.jump ?? 0;
        if (!tv && !row.stale) t.restore();
      }, row, tv);
      await settle();
      if (tv) await b.evaluate(() => { restoreTest.at = 149; });
      await b.key('Escape');
      await b.waitFor(() => !document.querySelector('#player-dialog[open], #player-slot video') && !window.__tvHarness?.player.active);
      await settle();
      const saved = await b.evaluate(() => JSON.parse(localStorage.getItem(restoreTest.key))?.position ?? null);
      await b.evaluate((row, tv) => {
        const t = restoreTest;
        if (row.skew) t.advance();
        if (!tv && (row.stale || row.overlap)) t.restore();
        if (row.switchUser) {
          window.__tvHarness.account({ username: 'other', csrf_token: 'different' });
          window.__tvHarness.account({ username: 'viewer', csrf_token: 'replaced' });
        }
        if (row.switchTitle) {
          const h = window.__tvHarness, group = h.lib.byMedia[12];
          h.player.open({ media: group.files[1].media, group });
        }
        t.release?.();
      }, row, tv);
      await settle();
      await b.evaluate(() => restoreTest.sessions.at(-1)?.(200));
      await settle();
      const before = await b.evaluate(() => restoreTest.puts);
      if (row.overlap) {
        await b.evaluate(() => restoreTest.sessions[0](503));
        await settle();
      }
      const result = await b.evaluate(() => ({
        puts: restoreTest.puts, reads: restoreTest.reads, observed: restoreTest.observed, seeks: restoreTest.seeks,
        remote: restoreTest.server().position, local: localStorage.getItem(restoreTest.key),
      }));
      assert.deepEqual(await b.errors(), [], 'no page or console errors');
      const cancelled = row.switchUser || row.switchTitle || row.other;
      const back = !tv && !row.stale; // the player is still open when the phone comes back
      const moved = back && row.there === 'newer', place = tv ? 149 : moved ? 77 : 155;
      assert.deepEqual(result.seeks, moved ? [77] : [], 'only a newer place there moves the person: ' + JSON.stringify(result));
      // The pause's own save goes out first, on the token the restore then replaces.
      const want = cancelled ? [[31, false], [149, false]] : tv ? [[31, false], [149, false], [149, true]]
        : row.stale === 'early' ? [[155, false], [155, false], [155, true]] : [[155, false], [place, true]];
      assert.deepEqual(result.puts, want, 'exact PUTs and token freshness');
      assert.deepEqual(before, want, 'the latest restore releases writers before the older reply');
      assert.equal(saved, row.blocked ? null : place, 'keep the observation until confirmed');
      const kept = !cancelled && !row.twice; // a fresh save of the place got through
      assert.equal(result.remote, row.there === 'newer' ? 77 : kept ? place : 77, 'the place the server ends on');
      if (row.skew) {
        assert.ok(result.observed > -3 && result.observed < (row.pause ?? 60) + 3,
          'the save is stamped on the server clock (a fast clock would be 300 s ahead): ' + result.observed);
        assert.equal(result.reads, back ? 2 : 1, 'calibrate this observation once (and the return reads the place there)');
      }
      assert.equal(await b.evaluate(() => restoreTest.sessions.length), row.overlap ? 2 : 1, 'bounded refresh');
      if (cancelled || row.twice) assert.equal(JSON.parse(result.local).position, 149);
      else assert.equal(result.local, null);
    } finally { await b.close(); }
  });
}
