// Bugfinder #227, TV team (clearstream-nas/docs/TV-FINDING-AND-PLAYER.md, "The start says when the library stops
// answering"): with the library paused, a start sat on a silent spinner for as long as it stayed away. A paused server
// keeps the connection open, so the start's asks got no answer and no error and "Reconnecting…" (a failed ask) never
// came. Now the player says the library is slow once one of its asks has waited 5 s, that it isn't answering at 20 s,
// and the words go once the answer comes; the start carries on by itself to the saved place.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");

const SLOW = "Your library is slow to answer. Still loading…";
const DOWN = "Waiting for your library…";

// playback-info held until the test lets it go, as the paused sandbox held it (curl: an answer after 20.0 s, connect 0.0 s).
const INFO = { mode: "transcode", duration: 5657.12, audio: [{ language: "eng", default: true }], convertible: true, downloading: null };
function heldInfo() {
  const gate = {};
  gate.until = new Promise((resolve) => { gate.go = resolve; });
  return gate;
}

test("#227: a start whose library stops answering says so at 5 s and 20 s, keeps the words through a press, then plays on by itself", async () => {
  const gate = heldInfo();
  const t = await tv({ library: [film(1)], position: 600,
    answers: { "/api/media/1/playback-info": async () => { await gate.until; return INFO; } } });
  await t.open(1);
  assert.equal(t.spinner(), true);
  await t.advance(3000);
  assert.equal(t.note(), "", "a short wait says nothing");
  await t.advance(2500);
  assert.equal(t.note(), SLOW, "words within about 5 s");
  assert.equal(t.spinner(), true);
  await t.tap("info"); await t.tap("down");
  await t.advance(1000);
  assert.equal(t.note(), SLOW, "a press keeps the words");
  await t.advance(14000);
  assert.equal(t.note(), DOWN, "at 20 s: it isn't answering");
  assert.equal(t.screen(), "player", "the player stays open, waiting");
  gate.go();
  await t.advance(1000);
  assert.notEqual(t.note(), DOWN);
  assert.equal(t.asked(/\/api\/media\/1\/hls\?/).length, 1, "the start went on to ask for the film");
  const from = +/start=([\d.]+)/.exec(t.asked(/\/api\/media\/1\/hls\?/)[0].query)[1];
  assert.ok(from > 590 && from <= 600, "from the saved place (its usual step back), not the start: " + from);
  await t.manifest(); await t.plays(from);
  assert.equal(t.note(), "", "the words go once the picture plays");
  assert.equal(t.spinner(), false);
});

test("#227: a stopped session ask (the film's own start) says the same, and the answer clears it", async () => {
  const t = await tv({ library: [film(1)], position: 0 });
  await t.open(1);
  await t.advance(6000, { answer: false });
  assert.equal(t.pending().length, 1);
  assert.equal(t.note(), SLOW);
  await t.answer();
  await t.advance(1000, { answer: false });
  assert.equal(t.note(), "", "answered: the slow words go before the picture");
  await t.manifest(); await t.plays(0);
  assert.equal(t.note(), "");
});

test("#227: a normal start waiting for the picture (no ask open) says no library words", async () => {
  const t = await tv({ library: [film(1)], position: 0 });
  await t.open(1); await t.answer();
  await t.advance(8000);
  assert.equal(t.pending().length, 0);
  assert.notEqual(t.note(), SLOW);
  assert.notEqual(t.note(), DOWN);
  await t.manifest(); await t.plays(0);
  assert.equal(t.note(), "");
});

test("#227: closing the player while it waits stops the watch: Home never shows the player's words", async () => {
  const gate = heldInfo();
  const t = await tv({ library: [film(1)],
    answers: { "/api/media/1/playback-info": async () => { await gate.until; return INFO; } } });
  await t.open(1);
  await t.advance(6000);
  assert.equal(t.note(), SLOW);
  await t.tap("back");
  await t.advance(25000);
  assert.notEqual(t.screen(), "player");
  gate.go();
  await t.advance(2000);
  assert.notEqual(t.screen(), "player", "a late answer opens nothing");
});

// Round 1 review (desk): the headers came, the body didn't. The ask counts until its body is read or fails, so the
// held body says the same words, and the failed read ends them (the start carries on with its fallback).
test("#227 r1: playback-info's headers answered but its body held 21 s says so, and the failed read ends it", async () => {
  const gate = heldInfo();
  const t = await tv({ library: [film(1)], position: 0,
    answers: { "/api/media/1/playback-info": reply(200, INFO, {}, gate.until) } });
  await t.open(1);
  await t.advance(5500);
  assert.equal(t.note(), SLOW, "a held body is a held answer");
  await t.advance(15500);
  assert.equal(t.note(), DOWN, "at 21 s: not a silent spinner");
  gate.go();
  await t.advance(1000);
  assert.notEqual(t.note(), DOWN, "the failed read ends the words");
  assert.equal(t.asked(/\/api\/media\/1\/hls\?/).length, 1, "the start went on to ask for the film");
  await t.answer(); await t.manifest(); await t.plays(0);
  assert.equal(t.note(), "");
});

// Round 1 review (desk): only the asks the start waits on count. The next episode's /display is optional, so a held
// one never says the library isn't answering once the start's own asks have answered.
test("#227 r1: a held /display (optional) says nothing; the start's own asks answered", async () => {
  const gate = heldInfo();
  const t = await tv({ library: [film(1)], position: 0,
    answers: { "/api/media/1/display": async () => { await gate.until; return {}; } } });
  await t.open(1); await t.answer();
  assert.equal(t.asked(/\/api\/media\/1\/display$/).length, 1, "the /display ask is out and held");
  for (let waited = 0; waited < 24000; waited += 3000) {
    await t.advance(3000);
    assert.equal(t.spinner(), true, "still waiting for the picture at " + (waited + 3000) + " ms");
    assert.equal(t.note(), "", "no library words at " + (waited + 3000) + " ms");
  }
  await t.manifest(); await t.plays(0);
  assert.equal(t.note(), "");
  gate.go();
});
