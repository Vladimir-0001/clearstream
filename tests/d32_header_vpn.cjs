'use strict';
// Day 32, round 2 (#412 review S2; docs/SOURCES.md "Day 32, round 2"): the header's service menu says "Downloads are off
// until a VPN is set up" in place of the download client's words only when the server says no VPN is set up
// (`vpn_off`). diskguard's downloads_stopped ("1 download stopped on an error", "disk full") never hides a client that
// is down. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_header_vpn.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.env.D32H_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  return source.slice(at, source.indexOf(to, at));
};

test('the header hides the client\'s words only for the VPN, never behind diskguard\'s', () => {
  const ctx = vm.createContext({});
  vm.runInContext(`${between('function serviceIssues(', 'let statusTimer')}; this.serviceIssues = serviceIssues;`, ctx);
  const say = (extra) => [...ctx.serviceIssues({ qbittorrent: 'qBittorrent unreachable: ConnectError', sources: { failing: [], checked: 1 }, ...extra })];
  assert.deepEqual(say({ downloads_stopped: 'Downloads are off until a VPN is set up', vpn_off: true }),
    ['Downloads are off until a VPN is set up']);
  // Fail-before: a server that never had a VPN showed "!" and "Service problem" for good. A failing source still shows.
  const never = { downloads_stopped: 'Downloads are off until a VPN is set up', vpn_off: true, no_vpn: true };
  assert.deepEqual(say(never), []);
  assert.deepEqual(say({ ...never, sources: { failing: ['Archive'], checked: 2 } }), ['Archive isn’t answering']);
  // Fail-before (c89f0791): only "1 download stopped on an error", the outage hidden.
  assert.deepEqual(say({ downloads_stopped: '1 download stopped on an error' }),
    ['Downloads are offline', '1 download stopped on an error']);
  assert.deepEqual(say({}), ['Downloads are offline']);
});
