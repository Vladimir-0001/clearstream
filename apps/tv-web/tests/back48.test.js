// 12-26 (clearstream-nas/docs/PLAY-NOW.md "Back to a playing film (TV, 12-26)"): on the Hisense a film that was
// playing when the viewer pressed Home came back paused (2 of 2, same on live). The Android shell pauses every
// <video> (ShellKeys.PAUSE) before the page turns hidden, and that pause counted as the viewer's. The rule, as on the
// iPhone: playing when you left = plays when you return, from the same second; paused by you = stays paused; away
// longer than about 30 minutes, or the film finished = shown paused, no sudden sound. Web only: the Samsung and LG
// apps load the same page, and the TV app people already have needs no new build.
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
// The page turns hidden or visible; `webkit` fires the older webOS/Tizen event too, as those browsers do.
async function setHidden(t, hidden, { webkit = false } = {}) {
  t.document.hidden = hidden;
  const names = webkit ? ["visibilitychange", "webkitvisibilitychange"] : ["visibilitychange"];
  for (const name of names) for (const fn of t.document.listeners.get(name) || []) fn({});
  await t.flush();
}
// TvShellActivity.onStop: ShellKeys.PAUSE pauses every <video>, then the WebView's onPause hides the page.
async function shellLeave(t) {
  t.video().pause();
  await t.flush();
  await setHidden(t, true);
}
const osd = (t) => t.H.screens.player.el.classList.contains("osd-on");

test("back: a film playing when Home was pressed (the shell pauses it first) plays on return, same second, same session", async () => {
  const t = await playing();
  const v = t.video();
  v.currentTime = 1234.5;
  await shellLeave(t);
  assert.equal(v.paused, true, "the shell paused it");
  await t.advance(20000);
  await setHidden(t, false);
  assert.equal(v.paused, false, "before: came back paused (Hisense, 12-26, 2 of 2)");
  assert.equal(v.currentTime, 1234.5, "from the same second");
  assert.equal(t.sessions.length, 1, "no new session");
  assert.equal(t.note(), "", "nothing said");
});

test("back: the page hidden first and the pause after (the system pausing a hidden page) plays on return", async () => {
  const t = await playing();
  await setHidden(t, true);
  t.video().pause();
  await t.flush();
  await t.advance(5000);
  await setHidden(t, false);
  assert.equal(t.video().paused, false);
});

test("back: a film that kept playing out of sight (webOS) is still playing, and nothing plays it twice", async () => {
  const t = await playing();
  const v = t.video();
  await setHidden(t, true);
  await t.advance(5000);
  const plays = v.plays;
  await setHidden(t, false);
  assert.equal(v.paused, false);
  assert.equal(v.plays, plays, "already playing: no extra play()");
});

test("back: paused by the viewer's remote, then Home: stays paused, also with Pause pressed just before Home", async () => {
  for (const gap of [0, 800, 10000]) {
    const t = await playing();
    await t.key("pause");
    const v = t.video();
    assert.equal(v.paused, true);
    await t.advance(gap);
    await shellLeave(t);
    await t.advance(20000);
    const plays = v.plays;
    await setHidden(t, false);
    assert.equal(v.paused, true, `Pause ${gap} ms before Home: the viewer's pause holds`);
    assert.equal(v.plays, plays, "no play() asked");
  }
});

test("back: away longer than 30 minutes (TV off and on): shown paused with its controls, no sudden sound", async () => {
  const t = await playing();
  const v = t.video();
  await shellLeave(t);
  await t.advance(31 * 60000);
  const plays = v.plays;
  await setHidden(t, false);
  assert.equal(v.paused, true, "no sound out of nowhere");
  assert.equal(v.plays, plays);
  assert.ok(osd(t), "its controls show, so it reads as paused and one press plays it");
});

test("back: away just under 30 minutes still plays on", async () => {
  const t = await playing();
  await shellLeave(t);
  await t.advance(29 * 60000);
  await setHidden(t, false);
  assert.equal(t.video().paused, false);
});

test("back: a finished film stays as it is", async () => {
  const t = await playing();
  const v = t.video();
  v.ended = true;
  await shellLeave(t);
  await t.advance(20000);
  const plays = v.plays;
  await setHidden(t, false);
  assert.equal(v.plays, plays, "the end is not played again");
});

test("back: a pause from outside long before Home (not the leave's) stays paused", async () => {
  const t = await playing();
  const v = t.video();
  v.pause(); // the TV's own overlay, a headset button: counted as the viewer's (outsidePause)
  await t.flush();
  await t.advance(10000);
  await shellLeave(t);
  await t.advance(20000);
  await setHidden(t, false);
  assert.equal(v.paused, true);
});

test("back: Samsung/LG fire both visibility events: one leave, one return, one play", async () => {
  const t = await playing();
  const v = t.video();
  v.pause(); await t.flush();
  await setHidden(t, true, { webkit: true });
  await t.advance(20000);
  const plays = v.plays;
  await setHidden(t, false, { webkit: true });
  assert.equal(v.paused, false);
  assert.equal(v.plays, plays + 1, "played once, not twice");
});

test("back: a second leave and return the same way plays again; a Pause pressed after it then holds", async () => {
  const t = await playing();
  const v = t.video();
  await shellLeave(t); await t.advance(5000); await setHidden(t, false);
  assert.equal(v.paused, false);
  await shellLeave(t); await t.advance(5000); await setHidden(t, false);
  assert.equal(v.paused, false, "second time too");
  await t.key("pause");
  await shellLeave(t); await t.advance(5000); await setHidden(t, false);
  assert.equal(v.paused, true, "the viewer's own pause");
});

// #237 (Android's D19-7 on the TV; docs/PLAY-NOW.md "Back on a paused film: the newest place"): paused here, the
// same account watched on, further, on another screen. Play here asks the server's point first and goes on from
// there; before, it played from this TV's old second and its saves wrote that older place over the newer one.
async function pausedHere(there) {
  const answers = {};
  const t = await tv({ library: [film(1)], session: vod, answers });
  await t.open(1); await t.answer(); await t.manifest(); await t.plays(40);
  const v = t.video();
  v.currentTime = 600;
  await t.key("pause");
  await t.advance(60000);
  const asked = [];
  answers["/api/playback/1"] = (req) => {
    if (req.method !== "GET") return { __reply: true, status: 204, body: null };
    asked.push(req);
    return there && there(t);
  };
  return { t, v, asked };
}
test("#237: Play after a pause goes on from a newer place another screen saved meanwhile", async () => {
  const { t, v, asked } = await pausedHere((t) => ({ position: 2400, duration: t.info.duration, updated_at: t.now() / 1000 - 10, server_time: t.now() / 1000 }));
  await t.key("playpause");
  assert.equal(asked.length, 1, "asked the server's point once");
  assert.equal(v.paused, false);
  assert.equal(v.currentTime, 2400, "before: on from 600, this TV's old place");
});
test("#237 guards: the server has this TV's own point, an older one, or no answer: on from here, as before", async () => {
  for (const [why, there] of [
    ["its own pause's save", (t) => ({ position: 600, duration: t.info.duration, updated_at: t.now() / 1000 - 60 })],
    ["another screen's older save", (t) => ({ position: 2400, duration: t.info.duration, updated_at: t.now() / 1000 - 3600 })],
    ["unknown (a failed ask)", () => ({ __reply: true, status: 500, body: { detail: "x" } })],
  ]) {
    const { t, v } = await pausedHere(there);
    await t.key("playpause");
    assert.equal(v.paused, false, why);
    assert.equal(v.currentTime, 600, why);
  }
});
test("#237: a short pause (under 5 s) plays at once, no ask", async () => {
  const t = await playing();
  await t.key("pause");
  await t.advance(2000);
  const before = t.requests.filter((r) => r.path === "/api/playback/1" && r.method === "GET").length;
  await t.key("playpause");
  assert.equal(t.video().paused, false);
  assert.equal(t.requests.filter((r) => r.path === "/api/playback/1" && r.method === "GET").length, before);
});
// #249 (desk review of #237): Pause pressed while Play's 2 s ask is out still sought and played when the ask ended:
// the late answer saw a paused film and took it for its own. A Pause now drops the ask; the film stays paused, here.
test("#249: Pause during Play's ask keeps the film paused where it is, whatever the ask answers, late or never", async () => {
  for (const [why, late] of [["no answer: the 2 s run out", false], ["a newer place answered after the Pause", true]]) {
    let answer;
    const { t, v } = await pausedHere((t) => new Promise((ok) => { answer = () => ok({ position: 2400, duration: t.info.duration, updated_at: t.now() / 1000 - 10, server_time: t.now() / 1000 }); }));
    await t.key("playpause");
    assert.equal(v.paused, true, why + ": still asking");
    await t.key("pause");
    if (late) answer();
    await t.advance(3000);
    assert.equal(v.paused, true, why + ": before, it played");
    assert.equal(v.currentTime, 600, why + ": before, it sought to the ask's place");
  }
});
// #249 r2 (desk, #1107 r1): the toggle is the other half. A second press during the ask (the remote's play/pause key, OK or
// Enter, the on-screen Play button) found the film still paused, asked again and played after 2 s. While the ask is out the
// toggle means Pause: one ask, and the film stays paused where it is, whatever the ask answers.
test("#249: the toggle pressed again during Play's ask pauses: play/pause key, OK, on-screen button", async () => {
  for (const [why, press] of [
    ["the remote's play/pause key", (t) => t.key("playpause")],
    ["OK (Enter) with the controls hidden, then on the bar", (t) => t.key("ok")],
    ["the on-screen Play button", async (t) => { await t.key("down"); await t.key("ok"); }],
  ]) {
    let answer;
    const { t, v, asked } = await pausedHere((t) => new Promise((ok) => { answer = () => ok({ position: 2400, duration: t.info.duration, updated_at: t.now() / 1000 - 10, server_time: t.now() / 1000 }); }));
    await press(t);
    assert.equal(asked.length, 1, why + ": Play asked");
    assert.equal(v.paused, true, why + ": still asking");
    await (why.startsWith("the on-screen") ? t.key("ok") : press(t));
    answer();
    await t.advance(3000);
    assert.equal(asked.length, 1, why + ": before, the second press asked again");
    assert.equal(v.paused, true, why + ": before, it played");
    assert.equal(v.currentTime, 600, why + ": stays where it was paused");
  }
});
