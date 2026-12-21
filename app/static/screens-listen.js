"use strict";
// Static Play (docs/SCREENS-CLIENT.md): the listener each open Static screen runs, shared by the web app (screens.js
// imports it) and the TV app (a script tag; it starts on its own there). A classic ES2016 script: the TVs run Chromium 53. It long-polls
// POST /api/screens {action: "listen"} with what this screen plays, does what another screen of the same person asks,
// and acks it. The host says when it may listen and what an open or a pause does (the adapter). Nothing here starts a
// download, replaces a busy player or answers for a person who is no longer the one signed in.
(function (root) {
  var HEX = /^[0-9a-f]{32}$/;
  var ACTS = { open: 1, pause: 1, resume: 1, back: 1, forward: 1 };
  var plays = new WeakMap();

  function hex() {
    var b = new Uint8Array(16), s = "";
    root.crypto.getRandomValues(b);
    for (var i = 0; i < 16; i++) s += (b[i] < 16 ? "0" : "") + b[i].toString(16);
    return s;
  }
  // A player instance's play id: new for each instance, so a pause meant for the film before never reaches the next.
  function playOf(key) {
    if (!plays.has(key)) plays.set(key, hex());
    return plays.get(key);
  }
  function fin(v) { return typeof v === "number" && isFinite(v) && v > 0 ? v : 0; }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  // The hosts' api never settles for a stale session (a switch, a sign-out): no listener may hang on one.
  function within(p, ms) {
    return Promise.race([p, wait(ms).then(function () { var e = new Error("timeout"); e.status = 0; throw e; })]);
  }
  function valid(c) {
    return !!c && ACTS[c.action] === 1 && HEX.test(c.receipt) && fin(c.media) === c.media && c.media % 1 === 0 &&
      fin(c.position) === c.position && (c.action === "open" ? c.play === null : HEX.test(c.play));
  }

  // a: {tv (the TV app: its own start below), api(path, opts) (the host's own: its session, its CSRF token), gen() (the host's session generation: a
  // switch or a sign-out moves it), idle() (signed in and may open a film now: for the TV, Home), player() -> null or
  // the film playing {s (this instance), media (its id), now(), paused, pauseIt(), playIt(), seekTo(t)} (the TV
  // player's own names), open({media, startAt}) (opens the film, false when it can't)}. A screen listens while it plays
  // or is idle, never hidden.
  function listen(a) {
    var screen = hex(), stopped = false, errors = 0, quick = 0, napping = null;
    function nap(ms) {
      return new Promise(function (r) {
        var t = setTimeout(done, ms);
        function done() { clearTimeout(t); napping = null; r(); }
        napping = done;
      });
    }
    function send(body) {
      body.screen = screen;
      return a.api("/api/screens", { method: "POST", json: body, noAuthRedirect: true });
    }
    function live() { return !document.hidden && (!!a.player() || a.idle()); }
    function ack(c, still, ok, position) {
      // A switched or signed-out screen says nothing: the sender's ask times out, as for a screen that is gone.
      if (still()) send({ action: "ack", receipt: c.receipt, ok: !!ok, position: fin(position) }).catch(function () {});
    }
    function run(c, still) {
      var p = a.player();
      if (c.action === "open") {
        // Only an idle screen opens a film; a busy one is never replaced.
        if (p || !a.idle()) return ack(c, still, false, 0);
        return within(a.api("/api/media/" + c.media), 4000).then(function (item) {
          if (!still() || !live() || a.player() || !a.idle()) return ack(c, still, false, 0);
          // The TV's idle screen ends on any press (idle.js listens on window): an open from another screen is one.
          if (a.tv) root.dispatchEvent(new Event("pointerdown"));
          ack(c, still, a.open({ media: item, startAt: c.position }) !== false, c.position);
        }, function () { ack(c, still, false, 0); });
      }
      if (!p || p.media !== c.media || playOf(p.s) !== c.play) return ack(c, still, false, p ? p.now() : 0);
      var step = c.action === "back" ? -10 : 10;
      return Promise.resolve(c.action === "pause" ? p.pauseIt() : c.action === "resume" ? p.playIt() : p.seekTo(fin(p.now() + step)))
        .then(function (r) {
          var q = a.player();
          ack(c, still, r !== false && !!q && q.s === p.s, q ? q.now() : 0);
        }, function () { ack(c, still, false, p.now()); });
    }
    function loop() {
      if (stopped) return;
      if (!live()) { nap(3000).then(loop); return; }
      var g = a.gen(), still = function () { return a.gen() === g; }, began = Date.now(), p = a.player();
      var body = p ? { media: p.media, position: fin(p.now()), paused: !!p.paused, play: playOf(p.s) }
        : { media: null, position: 0, paused: true, play: null };
      body.action = "listen";
      body.tv = !!a.tv;
      within(send(body), 30000).then(function (c) {
        errors = 0;
        // The next listen waits for the command: it says what this screen then plays.
        if (valid(c)) { quick = 0; return still() && live() ? run(c, still) : null; }
        // A wait is the server's to make (12 s idle, about 4 s playing). An answer that never waits (a mocked or
        // stale route) is asked again later and later, not in a tight loop.
        quick = Date.now() - began < 1000 ? Math.min(quick + 1, 7) : 0;
        return quick > 2 ? nap(Math.min(60000, 500 << quick)) : null;
      }, function (e) {
        if (e && e.name === "AbortError") return null;
        var st = e && e.status;
        errors++;
        // A server from before Static Play has no route: ask again in 15 minutes, not every few seconds.
        var ms = st === 404 || st === 405 ? 900000 : Math.min(120000, 1000 << Math.min(errors, 7));
        return nap(ms * (0.75 + Math.random() / 2));
      }).then(loop, loop);
    }
    loop();
    return {
      send: send,
      wake: function () { if (napping) napping(); },
      stop: function () { stopped = true; if (napping) napping(); },
    };
  }
  root.ClearstreamScreens = listen;
  // The TV app hands over its adapter as ClearstreamTv.screens (app.js, by the idle screen) and loads this file with a
  // script tag: it listens from about 9 s after the page opens, out of the way of the first paint.
  function boot(n) {
    var t = root.ClearstreamTv && root.ClearstreamTv.screens;
    if (t) listen(Object.assign({ tv: true }, t));
    else if (n < 20) setTimeout(function () { boot(n + 1); }, 9000);
  }
  setTimeout(function () { boot(0); }, 9000);
})(window);
