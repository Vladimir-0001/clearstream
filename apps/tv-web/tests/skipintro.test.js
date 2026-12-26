// Skip Intro on the TV (clearstream-nas/docs/SKIP-INTRO.md): GET /api/media/ID/intro is asked once per load. Inside
// a confident opening a "Skip Intro" pill shows. It never takes the focus and never moves on its own. With the
// controls hidden it is drawn selected and one OK skips (1 s after it shows); with them open OK keeps its job; Up
// reaches the pill and OK on it skips. Outside the opening, with no marker or with an old server (404), no pill.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply, series } = require("./tv_harness.js");

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });

async function episode(intro) {
  const answers = intro === undefined ? {} : { "/api/media/11/intro": () => intro };
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod, answers });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  return t;
}
const pill = (t) => t.H.screens.player.el.querySelector(".skip-intro");
const shown = (t) => !!pill(t) && !pill(t).classList.contains("hidden");
const onPill = (t) => t.H.nav.current === pill(t);
const asks = (t) => t.asked(/\/api\/media\/11\/intro$/).length;

test("inside the opening the pill shows without the focus; OK still pauses; Up then OK lands after the opening", async () => {
  const t = await episode({ start: 20, end: 50 });
  await t.plays(5);
  assert.equal(asks(t), 1);
  assert.equal(shown(t), false, "not before the opening");
  await t.plays(25);
  assert.equal(shown(t), true, "shown inside the opening");
  assert.match(pill(t).textContent, /Skip Intro/);
  assert.equal(onPill(t), false, "never takes the focus");
  await t.advance(3000);
  assert.equal(t.video().currentTime, 25, "never moves on its own");
  await t.tap("ok");
  assert.equal(t.video().paused, true, "with the controls open, OK still pauses (its usual job)");
  assert.equal(onPill(t), false);
  await t.plays(26);
  await t.tap("up");
  assert.equal(onPill(t), true, "Up reaches the pill");
  await t.tap("ok");
  assert.equal(t.video().currentTime, 50, "lands just after the opening");
  assert.equal(shown(t), false);
  assert.equal(onPill(t), false, "the focus is back on the bar, not on a hidden pill");
  assert.equal(asks(t), 1, "asked once per load");
});

test("seeking out hides it, seeking back shows it again; Back, Down, Left or Right on it only return the focus", async () => {
  const t = await episode({ start: 20, end: 50 });
  await t.plays(30);
  assert.equal(shown(t), true);
  await t.plays(49.5);
  assert.equal(shown(t), false, "gone in the opening's last second");
  await t.plays(120);
  assert.equal(shown(t), false, "gone after it");
  await t.plays(30);
  assert.equal(shown(t), true, "back in, shown again");
  await t.tap("up");
  assert.equal(onPill(t), true);
  await t.tap("back");
  assert.equal(onPill(t), false, "Back leaves the pill, it does not close the player");
  assert.equal(t.screen(), "player");
  assert.equal(t.video().currentTime, 30, "and does not skip");
  await t.tap("up");
  assert.equal(onPill(t), true);
  await t.tap("down");
  assert.equal(onPill(t), false);
  assert.equal(t.video().currentTime, 30);
  const osd = () => t.H.screens.player.el.classList.contains("osd-on");
  for (const key of ["left", "right", "down"]) {
    await t.tap("up");
    assert.equal(onPill(t), true);
    const before = osd();
    await t.tap(key);
    assert.equal(onPill(t), false, `${key} returns the focus`);
    assert.equal(osd(), before, `${key} does not open or close the overlay`);
    await t.advance(3000);
    assert.equal(t.video().currentTime, 30, `${key} on the pill does not seek`);
    assert.equal(shown(t), true, `${key} leaves the pill up`);
  }
  await t.tap("up");
  assert.equal(onPill(t), true);
  await t.plays(60);
  assert.equal(shown(t), false);
  assert.equal(onPill(t), false, "focus leaves a pill that hides under it");
});

test("media keys on the pill still act at once: Play/Pause toggles, Stop closes the player", async () => {
  const t = await episode({ start: 20, end: 50 });
  await t.plays(30);
  await t.tap("up");
  assert.equal(onPill(t), true);
  await t.tap("playpause");
  assert.equal(t.video().paused, true, "one press of Play/Pause pauses");
  assert.equal(onPill(t), false, "and the focus is back on the bar");
  assert.equal(t.video().currentTime, 30, "no skip");
  await t.tap("up");
  assert.equal(onPill(t), true);
  await t.tap("playpause");
  assert.equal(t.video().paused, false, "and plays again");
  await t.tap("up");
  await t.tap("stop");
  assert.notEqual(t.screen(), "player", "Stop closes the player");
  assert.equal(shown(t), false);
});

test("no marker, a bad marker, a failed ask or an old server: never a pill, Up does what it did", async () => {
  for (const answer of [null, { start: 20 }, { start: 20, end: 22 }, { start: null, end: 30 }, { start: "", end: 30 },
    { start: -5, end: 30 }, reply(500, "oops"), undefined]) {
    const t = await episode(answer);
    for (const at of [0, 25, 45, 60]) {
      await t.plays(at);
      assert.equal(shown(t), false, `no pill at ${at} for ${JSON.stringify(answer)}`);
    }
    await t.plays(25);
    await t.tap("up");
    assert.equal(onPill(t), false);
    assert.equal(asks(t), 1, "asked once, not every tick");
  }
});

test("the pill never carries over: opening the next title or leaving the player hides it at once", async () => {
  const t = await episode({ start: 20, end: 50 });
  await t.plays(25);
  await t.tap("up");
  assert.equal(onPill(t), true);
  await t.open(12, { startAt: 0 });
  assert.equal(shown(t), false, "hidden on open, before any time event");
  assert.equal(onPill(t), false, "and the focus is not left on it");
  await t.tap("up");
  assert.equal(onPill(t), false, "Up does not reach a dead pill");

  const u = await episode({ start: 20, end: 50 });
  await u.plays(25);
  assert.equal(shown(u), true);
  await u.tap("back");
  assert.notEqual(u.screen(), "player");
  assert.equal(shown(u), false, "hidden when the player closes");
});

// ----- one OK skips (the lead's call, 12-24): controls hidden + the pill up = drawn selected, OK skips

const ENDS = { start: 20, end: 50 };
const osdOn = (t) => t.H.screens.player.el.classList.contains("osd-on");
const armed = (t) => !!pill(t) && pill(t).classList.contains("armed");
// The controls hide on their own after 5 s of play; the pill has then shown for more than 1 s.
async function hiddenControls(t) {
  await t.advance(6000);
  assert.equal(osdOn(t), false, "the controls hid on their own");
}
async function oneOkSkips(t, why) {
  assert.equal(shown(t), true, `${why}: the pill is up`);
  assert.equal(armed(t), true, `${why}: drawn selected`);
  await t.tap("ok");
  assert.equal(t.video().currentTime, 50, `${why}: one OK lands just after the opening`);
  assert.equal(shown(t), false);
  assert.equal(t.video().paused, false, "and it does not pause");
}

test("one OK: controls hidden and the pill showing, it is drawn selected and OK skips", async () => {
  const t = await episode(ENDS);
  await t.plays(25);
  await hiddenControls(t);
  assert.equal(onPill(t), false, "selected, not focused: the D-pad focus does not move");
  await oneOkSkips(t, "controls hidden");
});

test("one OK: for the first 1 s after it appears, OK still pauses", async () => {
  const t = await episode(ENDS);
  await t.plays(10);
  await hiddenControls(t);
  await t.plays(25); // it appears now
  assert.equal(shown(t), true);
  assert.equal(armed(t), false, "not selected in its first second");
  await t.tap("ok");
  assert.equal(t.video().paused, true, "a pause already on its way pauses");
  assert.equal(t.video().currentTime, 25, "and does not skip");
  assert.equal(shown(t), true, "the pill stays up");
  await t.tap("playpause");
  await t.plays(26);
  await hiddenControls(t);
  await oneOkSkips(t, "after its first second");
});

test("one OK: Play/Pause always pauses; with the controls open OK acts on the focused control; Up and Back as before", async () => {
  const t = await episode(ENDS);
  await t.plays(25);
  await hiddenControls(t);
  await t.tap("playpause");
  assert.equal(t.video().paused, true, "Play/Pause pauses, the pill up and selected or not");
  assert.equal(t.video().currentTime, 25);
  assert.equal(osdOn(t), true, "paused: the controls are open");
  assert.equal(armed(t), false, "controls open: not selected");
  await t.tap("ok");
  assert.equal(t.video().currentTime, 25, "controls open: OK is the focused control's, not a skip");
  assert.equal(t.video().paused, false, "the scrubber's OK plays again");
  await t.tap("info"); // Info puts the controls away
  assert.equal(osdOn(t), false);
  assert.equal(armed(t), true, "controls hidden again: selected again");
  await t.tap("down");
  assert.equal(osdOn(t), true, "Down opens the controls as before");
  await t.tap("ok");
  assert.equal(t.video().currentTime, 25, "still no skip");
  assert.equal(t.video().paused, true, "the scrubber's OK paused");
  await t.tap("playpause");
  await t.plays(25);
  await hiddenControls(t);
  await t.tap("up");
  assert.equal(onPill(t), true, "Up still reaches the pill");
  await t.tap("down");
  assert.equal(onPill(t), false);
  await oneOkSkips(t, "after Up, Down");

  const u = await episode(ENDS);
  await u.plays(25);
  await hiddenControls(u);
  await u.tap("back");
  assert.notEqual(u.screen(), "player", "Back closes the player as before");
});

test("one OK: after a skip, or once the pill goes, OK pauses again at once", async () => {
  const t = await episode(ENDS);
  await t.plays(25);
  await hiddenControls(t);
  await oneOkSkips(t, "first skip");
  await t.plays(50);
  assert.equal(armed(t), false);
  await t.tap("ok");
  assert.equal(t.video().paused, true, "right after the skip, OK pauses");
  assert.equal(t.video().currentTime, 50);

  const u = await episode(ENDS);
  await u.plays(25);
  await hiddenControls(u);
  assert.equal(armed(u), true);
  await u.plays(49.5);
  assert.equal(shown(u), false, "gone in the opening's last second");
  assert.equal(armed(u), false);
  await u.tap("ok");
  assert.equal(u.video().paused, true, "the pill gone, OK pauses");
  assert.equal(u.video().currentTime, 49.5);
  await u.tap("playpause");
  await u.plays(30); // back into the opening: a new first second
  await u.tap("ok");
  assert.equal(u.video().paused, true, "shown again: OK pauses in its first second");
  await u.tap("playpause");
  await u.plays(31);
  await hiddenControls(u);
  await oneOkSkips(u, "shown again, after its first second");
});

test("one OK: never over Up next", async () => {
  const answers = { "/api/media/11/intro": () => ({ start: 1150, end: 1260 }),
    "/api/media/11/credits": () => ({ start: 1180, duration: 1300 }) };
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod, answers });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1100); // the credits are asked 200 s from the end
  await t.plays(1160);
  await hiddenControls(t);
  assert.equal(armed(t), true, "the pill alone: selected");
  await t.plays(1190);
  assert.match(t.upnext(), /Up next/);
  assert.equal(shown(t), false, "Up next wins");
  assert.equal(armed(t), false);
  await t.tap("ok");
  assert.notEqual(t.video().currentTime, 1260, "OK is Up next's, never a skip");
});

test("one OK: never over an error card; the card's button takes OK", async () => {
  const ended = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-ended" ? "encoder" : null) };
  const stops = async (t, listed) => { // the current load's encoder stops at `listed` s of film (encoder.test.js)
    const start = +/start=([\d.]+)/.exec(t.sessions[t.sessions.length - 1].query)[1];
    t.client().fire(t.Hls.Events.LEVEL_LOADED, { details: { live: true, edge: listed - start, fragments: [] } });
    t.client().raise({ fatal: true, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError", networkDetails: ended });
    await t.flush();
  };
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" },
    answers: { "/api/media/11/intro": () => ({ start: 20, end: 200 }) } });
  await t.open(11, { startAt: 40 });
  await t.answer();
  await t.manifest();
  await t.plays(0);
  await stops(t, 51);
  await t.answer();
  await t.manifest();
  await t.plays(0);
  await hiddenControls(t);
  assert.equal(armed(t), true, "the pill alone: selected");
  await stops(t, 53); // a second stop near the first: the damage card
  const card = t.document.body.querySelector(".modal");
  assert.ok(card, "the card shows");
  assert.equal(shown(t), false, "the card wins");
  assert.equal(armed(t), false);
  await t.key("ok");
  assert.equal(t.document.body.querySelector(".modal"), null, "OK is the card's first button");
  assert.match(t.sessions[t.sessions.length - 1].query, /^start=113/, "Skip ahead 1 minute, not Skip Intro (200)");
});
