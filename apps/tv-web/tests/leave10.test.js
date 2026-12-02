// Day 10 (clearstream-nas/docs/PLAY-NOW.md "Day 10: apps"; the web player's day-9 rule, docs/IOS-PLAYBACK.md "Day 9:
// closing without saying goodbye"): a TV whose viewer pressed Home with the film paused said nothing to the NAS, which
// held the session, its screen place and its encoder until its 75 s park. Now a native-VOD session is parked as the
// app leaves (POST …/park), its loading stops so nothing revives it out of sight, and a reconnect just after coming
// back says "Loading this part again…", not "Reconnecting…".
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

async function playing(options = {}) {
  const t = await tv({ library: [film(1)], session: vod, ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  return t;
}
async function setHidden(t, hidden) {
  t.document.hidden = hidden;
  for (const fn of t.document.listeners.get("visibilitychange") || []) fn({});
  await t.flush();
}
const parks = (t) => t.requests.filter((r) => r.method === "POST" && /\/park$/.test(r.path));

test("day 10: Home with the film paused parks its session at once, and stops its loading first", async () => {
  const t = await playing();
  await t.key("pause");
  const hls = t.client();
  let started = null;
  hls.startLoad = (at) => { started = at; };
  await setHidden(t, true);
  assert.equal(parks(t).length, 1);
  const park = parks(t)[0];
  assert.equal(park.path, "/api/media/hls/s0/park");
  assert.equal(park.headers["X-CSRF-Token"], "csrf-test", "a CSRF write, as the server asks");
  assert.equal(hls.stoppedLoad, 1, "hls.js asks nothing more out of sight");
  const feed = t.ctx.__csTv.feed;
  assert.equal(feed.held, true, "nor does the feed: a fragment request would revive it");
  await t.advance(30000);
  assert.equal(parks(t).length, 1, "once a leave");
  assert.equal(t.asked(/\/hls\/s0\/(seg|init)/).length, 0);
  await setHidden(t, false);
  assert.equal(feed.held, false, "back: the feed goes on, and its next request revives the session");
  assert.equal(started, -1, "and hls.js loads again from where it is");
  assert.equal(t.sessions.length, 1, "nothing extra asked: no new session");
  assert.equal(t.note(), "", "nothing said");
  await setHidden(t, true);
  assert.equal(parks(t).length, 2, "the next leave parks it again");
});

test("day 10: playing out of sight is a session in use; a pause while away parks it then", async () => {
  const t = await playing();
  await setHidden(t, true);
  assert.equal(parks(t).length, 0);
  t.video().pause(); // the TV's own overlay, or the system pausing a hidden app
  await t.flush();
  assert.equal(parks(t).length, 1);
});

test("day 10: an event session is never parked (the NAS can't revive one)", async () => {
  const t = await playing({ session: null });
  await t.key("pause");
  await setHidden(t, true);
  assert.equal(parks(t).length, 0);
});

test("day 10: a reconnect just after coming back says the leave's words; a later one says Reconnecting…", async () => {
  const t = await playing();
  await t.key("pause");
  await setHidden(t, true);
  await t.advance(120000);
  await setHidden(t, false);
  // The NAS couldn't keep it (no room to revive): its 404, as hls.js reports a lost session.
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
  await t.flush();
  assert.equal(t.note(), "Loading this part again…");
  await t.advance(1000);
  assert.equal(t.sessions.length, 2, "a new session at the same spot");
  assert.match(t.sessions[1].query, /^start=40\.00&audio=0&native_vod=true/);
  await t.manifest();
  assert.equal(t.note(), "Ready. Paused at 0:40.", "the paused film is ready again, and says so");
  await t.advance(6000);
  t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "fragLoadError" });
  await t.flush();
  assert.equal(t.note(), "Reconnecting…", "a real outage later");
});
