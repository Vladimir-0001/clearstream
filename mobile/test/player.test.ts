import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";
import { Origin } from "../src/navigation";
import { bridgeScript } from "../src/bridge";
import {
  cueAt,
  errorWords,
  mergeCues,
  nextShown,
  UP_NEXT_FLOOR,
  watchPoint,
  parsePlayer,
  parseVtt,
  playerScript,
  seeked,
  serverUrl,
} from "../src/player";

// The app's own player (src/player.ts, README "Native player"): the page hands it a film; the app checks every field.
const ORIGIN: Origin = "https://clearstream.example:8451";
const OTHER: Origin = "https://clearstream.example:21339";
const PAGE = ORIGIN + "/#/home";
const play = (extra: Record<string, unknown> = {}) =>
  JSON.stringify({
    type: "play",
    src: "/api/media/hls/s0/index.m3u8?playback_token=tok",
    title: "A Film",
    sub: "S1 E3 · Pilot",
    art: "/api/entertainment/art?u=x&w=1280",
    at: 600,
    paused: false,
    next: "Next episode S1 E4",
    nextAt: 2700,
    id: 7,
    session: "s0",
    offset: 0,
    duration: 2820,
    clock: -1500,
    credits: 2700,
    ...extra,
  });

test("a film from the open server's page: the stream made absolute on that server, every field kept", () => {
  assert.deepEqual(parsePlayer(play(), PAGE, ORIGIN), {
    type: "play",
    src: ORIGIN + "/api/media/hls/s0/index.m3u8?playback_token=tok",
    title: "A Film",
    sub: "S1 E3 · Pilot",
    art: ORIGIN + "/api/entertainment/art?u=x&w=1280",
    at: 600,
    paused: false,
    next: "Next episode S1 E4",
    nextAt: 2700,
    id: 7,
    session: "s0",
    offset: 0,
    duration: 2820,
    clock: -1500,
    credits: 2700,
  });
  // An absolute address on the same server is the same stream.
  assert.equal(
    parsePlayer(
      play({ src: ORIGIN + "/api/media/7/stream?play=1" }),
      PAGE,
      ORIGIN,
    )?.type,
    "play",
  );
});

test("only the open server's own page may hand over a film", () => {
  for (const url of [
    OTHER + "/#/home", // the other saved server
    "https://evil.example/", // another site
    ORIGIN + "/static/index.html", // a page that isn't the app
    "https://user:pw@clearstream.example:8451/",
    "not a url",
  ])
    assert.equal(parsePlayer(play(), url, ORIGIN), null, url);
});

test("a stream anywhere but this server's media API is refused", () => {
  for (const src of [
    "https://evil.example/api/media/1/stream",
    OTHER + "/api/media/1/stream",
    "javascript:alert(1)",
    "data:video/mp4;base64,AAAA",
    "file:///etc/passwd",
    "/static/app.js",
    "/api/../../etc/passwd",
    "//evil.example/api/media/1/stream",
    "https://user:pw@clearstream.example:8451/api/media/1/stream",
    "",
    42,
    null,
  ])
    assert.equal(parsePlayer(play({ src }), PAGE, ORIGIN), null, String(src));
  // Artwork from elsewhere is dropped (the film still plays), never fetched.
  assert.equal(
    (
      parsePlayer(
        play({ art: "https://tracker.example/pixel.png" }),
        PAGE,
        ORIGIN,
      ) as any
    )?.art,
    null,
  );
});

test("malicious or broken messages are refused or bounded", () => {
  for (const data of [
    "",
    "not json",
    "null",
    "[]",
    '{"type":"state"}',
    '{"type":"evil"}',
    play({ at: -1 }),
    play({ at: Number.MAX_VALUE }),
    play({ at: "600" }),
    play({ title: 5 }),
    play({ pad: "x".repeat(5000) }), // a play message is a few hundred bytes
  ])
    assert.equal(parsePlayer(data, PAGE, ORIGIN), null, data.slice(0, 60));
  // Words that reach the lock screen: control characters out, length cut.
  const film = parsePlayer(
    play({ title: "Bad\u0000\u001b[31mTitle" + "y".repeat(400), next: 7 }),
    PAGE,
    ORIGIN,
  );
  assert.equal(film?.type === "play" && film.title.length, 200);
  assert.ok(film?.type === "play" && !/[\u0000-\u001f]/.test(film.title));
  assert.equal(film?.type === "play" && film.next, null);
  assert.equal(film?.type === "play" && film.paused, false);
  assert.equal(
    parsePlayer(play({ paused: "yes" }), PAGE, ORIGIN)?.type === "play" &&
      (parsePlayer(play({ paused: "yes" }), PAGE, ORIGIN) as any).paused,
    false,
  );
});

test("subtitles: the page's tracks and pick, bounded; cues read as text, never markup, each once", () => {
  const subs = parsePlayer(
    JSON.stringify({
      type: "subs",
      list: [
        { id: "en", label: "English" },
        { id: "es", label: "Spanish" },
      ],
      on: "es",
    }),
    PAGE,
    ORIGIN,
  );
  assert.deepEqual(subs, {
    type: "subs",
    list: [
      { id: "en", label: "English" },
      { id: "es", label: "Spanish" },
    ],
    on: "es",
  });
  // A pick that isn't on the list is Off.
  assert.equal(
    (
      parsePlayer(
        JSON.stringify({
          type: "subs",
          list: [{ id: "en", label: "English" }],
          on: "fr",
        }),
        PAGE,
        ORIGIN,
      ) as any
    ).on,
    null,
  );
  assert.equal(
    parsePlayer(
      JSON.stringify({
        type: "subs",
        list: Array(61).fill({ id: "a", label: "A" }),
      }),
      PAGE,
      ORIGIN,
    ),
    null,
  );
  assert.equal(
    parsePlayer(
      JSON.stringify({ type: "subs", list: [{ id: "", label: "A" }] }),
      PAGE,
      ORIGIN,
    ),
    null,
  );
  const vtt =
    "WEBVTT\n\nNOTE clearstream-partial\n\n00:00:01.000 --> 00:00:03.500\n<i>Hello</i> {\\an8}there\n<script>x</script>\n\n00:01:00,000 --> 00:01:02,000\nLater";
  const cues = parsePlayer(
    JSON.stringify({
      type: "cues",
      id: "en",
      vtt: vtt + "\n\n" + vtt,
      shift: 600,
      add: true,
    }),
    PAGE,
    ORIGIN,
  );
  assert.deepEqual(cues, {
    type: "cues",
    id: "en",
    shift: 600,
    add: true,
    cues: [
      { start: 1, end: 3.5, text: "Hello there\nx" },
      { start: 60, end: 62, text: "Later" },
    ],
  });
  assert.equal(
    (
      parsePlayer(
        JSON.stringify({ type: "cues", id: "en", vtt, shift: "x" }),
        PAGE,
        ORIGIN,
      ) as any
    ).shift,
    0,
  );
  assert.equal(
    parsePlayer(
      JSON.stringify({ type: "cues", id: "en", vtt: "x".repeat(2_000_001) }),
      PAGE,
      ORIGIN,
    ),
    null,
  );
  assert.deepEqual(parsePlayer('{"type":"stop"}', PAGE, ORIGIN), {
    type: "stop",
  });
  assert.equal(parsePlayer('{"type":"stop"}', OTHER + "/", ORIGIN), null);
});

test("the cue on screen follows the clock; Next shows near the end; a jump is a seek", () => {
  const cues = parseVtt(
    "00:00:01.000 --> 00:00:04.000\nOne\n\n00:00:03.000 --> 00:00:05.000\nTwo",
  );
  assert.equal(cueAt(cues, 0.5), "");
  assert.equal(cueAt(cues, 2), "One");
  assert.equal(cueAt(cues, 3.5), "One\nTwo");
  assert.equal(cueAt(cues, 6), "");
  const film = JSON.parse(play()) as any;
  assert.equal(nextShown(film, 100, 3000, false), false);
  assert.equal(nextShown(film, 2900, 3000, false), true);
  assert.equal(nextShown(film, 100, 3000, true), true);
  assert.equal(nextShown({ ...film, next: null }, 2990, 3000, true), false);
  assert.equal(seeked(100, 100.5, 0.5), false);
  assert.equal(seeked(100, 400, 0.5), true);
  assert.equal(seeked(100, 100, 0), false);
});

test("what the app tells the page is plain JSON for that server's page only, whatever the words", () => {
  const script = playerScript(
    {
      type: "failed",
      t: 12.3456,
      error: "x');alert(1);//\u0000" + "e".repeat(300),
    },
    ORIGIN,
  );
  assert.ok(
    script.startsWith(
      `if(location.origin===${JSON.stringify(ORIGIN)} && location.pathname==='/')`,
    ),
  );
  const json = JSON.parse(
    script.slice(script.indexOf("player(") + 7, script.lastIndexOf(");}true;")),
  );
  assert.equal(json.type, "failed");
  assert.equal(json.t, 12.35);
  assert.equal(json.error.length, 150);
  assert.ok(!json.error.includes("\u0000"));
  assert.throws(() =>
    playerScript(
      { type: "time", t: 1, playing: true },
      "javascript:alert(1)" as Origin,
    ),
  );
  assert.throws(() => playerScript({ type: "evil" } as any, ORIGIN));
  assert.equal(
    JSON.parse(
      playerScript({ type: "time", t: NaN, playing: true }, ORIGIN).match(
        /player\((.*)\);\}/,
      )![1],
    ).t,
    0,
  );
});

// The bridge in the website's real page (jsdom), as the shell injects it.
const fixture = readFileSync(
  new URL("../../app/static/index.html", import.meta.url),
  "utf8",
);
function page(url = PAGE) {
  const dom = new JSDOM(fixture, { url, runScripts: "outside-only" });
  const messages: string[] = [];
  Object.assign(dom.window, {
    ReactNativeWebView: { postMessage: (data: string) => messages.push(data) },
  });
  dom.window.eval(bridgeScript(ORIGIN));
  return { messages, w: dom.window as any };
}

test("the bridge hands a film over and hears the app back; nothing else crosses", () => {
  const { messages, w } = page();
  const heard: unknown[] = [];
  assert.equal(
    w.__clearView.play(
      {
        src: "/api/media/hls/s0/index.m3u8",
        title: "A Film",
        type: "state",
        id: 7,
        session: "s0",
      },
      (e: unknown) => heard.push(e),
    ),
    true,
  );
  const sent = JSON.parse(messages.at(-1)!);
  assert.equal(
    sent.type,
    "play",
    "a film is always a play message, whatever the page put in it",
  );
  assert.ok(parsePlayer(messages.at(-1)!, PAGE, ORIGIN));
  // The page can't pass a state message (the shell's chrome) or anything else through tell.
  const before = messages.length;
  assert.equal(
    w.__clearView.tell({
      type: "state",
      route: "home",
      canBack: true,
      modal: true,
      authenticated: true,
    }),
    false,
  );
  assert.equal(w.__clearView.tell("play"), false);
  assert.equal(messages.length, before);
  assert.equal(w.__clearView.tell({ type: "subs", list: [], on: null }), true);
  // The app's events reach the page's listener, through the same origin check as Back and the tabs.
  w.eval(playerScript({ type: "time", t: 5, playing: true }, ORIGIN));
  w.eval(playerScript({ type: "close", t: 6 }, ORIGIN));
  assert.deepEqual(JSON.parse(JSON.stringify(heard)), [
    { type: "time", t: 5, playing: true },
    { type: "close", t: 6 },
  ]);
  // A listener that throws never breaks the bridge.
  w.__clearView.play({ src: "/api/media/1/stream", title: "B" }, () => {
    throw new Error("boom");
  });
  assert.doesNotThrow(() => w.eval(playerScript({ type: "first" }, ORIGIN)));
});

test("on another server's page the app's events go nowhere", () => {
  const { w } = page(OTHER + "/#/home");
  assert.equal(w.__clearView, undefined, "the bridge isn't there at all");
  assert.doesNotThrow(() =>
    w.eval(playerScript({ type: "close", t: 1 }, ORIGIN)),
  );
});

test("build 6 ships the player: expo-video with sound out of sight and Picture in Picture, version 1.0.2", () => {
  const app = JSON.parse(
    readFileSync(new URL("../app.json", import.meta.url), "utf8"),
  ).expo;
  assert.equal(
    app.version,
    "1.0.2",
    "native code: a new version, so 1.0.1's build never gets this JavaScript over the air",
  );
  assert.deepEqual(app.runtimeVersion, { policy: "appVersion" });
  const video = app.plugins.find(
    (p: unknown) => Array.isArray(p) && p[0] === "expo-video",
  );
  assert.deepEqual(video?.[1], {
    supportsBackgroundPlayback: true,
    supportsPictureInPicture: true,
  });
  assert.ok(app.ios.infoPlist.UIBackgroundModes.includes("audio"));
  assert.equal(serverUrl("/api/x", ORIGIN, "/api/"), ORIGIN + "/api/x");
});

// ----- Round 2 (the merge desk's review of #418)
test("a film carries what the app's server calls need, each checked: a media id, a session id, the clock", () => {
  for (const extra of [
    { id: 0 },
    { id: -1 },
    { id: 1.5 },
    { id: "7" },
    { id: undefined },
    { session: "../x" },
    { session: "s 0" },
    { session: "x".repeat(65) },
    { offset: -1 },
    { duration: "2820" },
    { nextAt: -5 },
    { credits: "2700" },
  ])
    assert.equal(
      parsePlayer(play(extra), PAGE, ORIGIN),
      null,
      JSON.stringify(extra),
    );
  const direct = parsePlayer(
    play({ session: null, clock: 1e12, nextAt: null, credits: null }),
    PAGE,
    ORIGIN,
  ) as any;
  assert.equal(direct.session, null, "a direct file has no session");
  assert.equal(direct.clock, 0, "an absurd clock offset is none");
  assert.equal(direct.nextAt, null);
});

test("S1: what the page learns later (meta) is checked like a film's own fields", () => {
  assert.deepEqual(
    parsePlayer(
      JSON.stringify({
        type: "meta",
        title: "Show",
        sub: "S1 E1",
        next: "Next episode S1 E2",
        nextAt: 2700,
        credits: 2700,
      }),
      PAGE,
      ORIGIN,
    ),
    {
      type: "meta",
      title: "Show",
      sub: "S1 E1",
      next: "Next episode S1 E2",
      nextAt: 2700,
      credits: 2700,
    },
  );
  assert.deepEqual(
    parsePlayer(
      JSON.stringify({ type: "meta", next: null, nextAt: null }),
      PAGE,
      ORIGIN,
    ),
    { type: "meta", next: null, nextAt: null },
  );
  for (const bad of [
    { title: "" },
    { title: 5 },
    { nextAt: -1 },
    { credits: "x" },
  ])
    assert.equal(
      parsePlayer(JSON.stringify({ type: "meta", ...bad }), PAGE, ORIGIN),
      null,
      JSON.stringify(bad),
    );
  assert.equal(
    parsePlayer(
      JSON.stringify({ type: "meta", title: "x" }),
      OTHER + "/",
      ORIGIN,
    ),
    null,
  );
});

test("N1 (guard): a post from the trailer's frame is refused: the message's url is the posting frame's own", () => {
  // react-native-webview gives onMessage the frame's own URL (RNCWebViewImpl.m: message.frameInfo.request.URL).
  assert.equal(
    parsePlayer(play(), "https://www.youtube-nocookie.com/embed/abc", ORIGIN),
    null,
  );
});

test("S5: windows of a track join the cues held, each once, never past the cap; a whole track replaces them", () => {
  const a = parseVtt(
    "00:00:01.000 --> 00:00:02.000\nOne\n\n00:00:03.000 --> 00:00:04.000\nTwo",
  );
  const b = parseVtt(
    "00:00:03.000 --> 00:00:04.000\nTwo\n\n00:00:05.000 --> 00:00:06.000\nThree",
  );
  assert.deepEqual(
    mergeCues(a, b, true).map((c) => c.text),
    ["One", "Two", "Three"],
  );
  assert.deepEqual(
    mergeCues(a, b, false).map((c) => c.text),
    ["Two", "Three"],
  );
  const many = Array.from({ length: 20005 }, (_, i) => ({
    start: i,
    end: i + 0.5,
    text: `c${i}`,
  }));
  assert.equal(mergeCues(many, [], true).length, 20000);
});

// The floor matches app.js's: tests/native_player.cjs compares them (it runs when app.js changes; the mobile suite
// reads only the app's own files, scripts/ci/testmap.py, #418 re-check B1).
test("S6: the watch point is the web player's, credits included (app.js watchPoint and upNextFrom)", () => {
  assert.ok(UP_NEXT_FLOOR > 0 && UP_NEXT_FLOOR < 1);
  assert.equal(watchPoint(1000, 2820, null), 1000);
  assert.equal(watchPoint(3000, 2820, null), 2820);
  assert.equal(
    watchPoint(2710, 2820, 2700),
    2820,
    "closing in the credits: watched",
  );
  assert.equal(watchPoint(2690, 2820, 2700), 2690);
  assert.equal(
    watchPoint(2000, 2820, 1000),
    2000,
    "credits too early (under the floor) aren't credits",
  );
});

test("N6: the player's error words never carry the stream's address or its token", () => {
  const words = errorWords(
    "Load failed for https://srv.example/api/media/hls/s0/index.m3u8?playback_token=SECRET\u0000 x playback_token=AAA",
  );
  assert.ok(!/SECRET|AAA|srv\.example/.test(words), words);
  assert.ok(!words.includes("\u0000"));
  const script = playerScript(
    {
      type: "failed",
      t: 1,
      error: "at https://srv.example/x?playback_token=SECRET",
    },
    ORIGIN,
  );
  assert.ok(!script.includes("SECRET"));
});

test("the app's own events and the `page` mark reach the page as plain JSON", () => {
  const read = (s: string) => JSON.parse(s.match(/player\((.*)\);\}/)![1]);
  for (const type of ["taken", "touch", "stopped", "first"] as const)
    assert.deepEqual(read(playerScript({ type }, ORIGIN)), { type });
  assert.deepEqual(
    read(playerScript({ type: "pause", t: 3, page: true }, ORIGIN)),
    { type: "pause", t: 3, page: true },
  );
  assert.deepEqual(
    read(playerScript({ type: "pause", t: 3, page: false }, ORIGIN)),
    { type: "pause", t: 3 },
  );
  const film = { ...(JSON.parse(play()) as any), nextAt: 2700 };
  assert.equal(
    nextShown(film, 2650, 2820, false),
    false,
    "S6: from the end card's own point",
  );
  assert.equal(nextShown(film, 2700, 2820, false), true);
});
