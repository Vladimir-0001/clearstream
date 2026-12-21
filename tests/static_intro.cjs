'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const read = file => fs.readFileSync(path.join(__dirname, '../app/static', file), 'utf8');
const js = read('intro.js');

function launch(options = {}, storage = new Map()) {
  let now = options.late || 0, frame, overlay, outline, timer;
  const handlers = new Map();
  const still = {matches: !!options.reduce};
  const ctx = new Proxy({
    createImageData: () => ({data: new Uint8ClampedArray(40)}),
    createRadialGradient: () => ({addColorStop() {}}),
  }, {get: (obj, key) => obj[key] || (() => {})});
  const bag = {
    location: {hash: options.hash || '', search: options.query || '', pathname: options.tv ? '/tv/' : '/'},
    Path2D: class {constructor(d) { outline = d; }},
    document: {
      hidden: !!options.hidden, readyState: 'loading',
      documentElement: {classList: {contains: () => !!options.warm}},
      body: {appendChild(el) { overlay = el; }},
      removeEventListener() {},
      createElement: () => ({
        style: {}, getContext: () => options.noCanvas ? null : ctx,
        setAttribute(k, v) { this[k] = v; }, remove() { overlay = null; },
      }),
    },
    ReactNativeWebView: options.ios,
    ClearstreamShell: options.shell,
    sessionStorage: {
      getItem(k) { if (options.noStorage) throw Error('private'); return storage.get(k); },
      setItem(k, v) { storage.set(k, v); },
    },
    innerWidth: 390, innerHeight: 844, devicePixelRatio: 3,
    performance: {now: () => now}, matchMedia: () => still,
    addEventListener(k, fn) { handlers.set(k, fn); }, removeEventListener(k) { handlers.delete(k); },
    requestAnimationFrame(fn) { frame = fn; }, cancelAnimationFrame() { frame = null; },
    setTimeout(fn) { timer = fn; }, clearTimeout() { timer = null; },
  };
  bag.window = bag;
  vm.runInNewContext(js, bag);
  return {
    get overlay() { return overlay; }, get outline() { return outline; },
    advance(t) { now = t; frame?.(); }, fire(e) { handlers.get(e)?.({type:e}); },
    resize(w, h) { bag.innerWidth = w; bag.innerHeight = h; this.fire('resize'); },
    expire() { timer(); }, still,
    clean() { assert.ok(!overlay && !timer && !frame && !handlers.size); },
  };
}
test('cold start draws the shipped mark once per surface, caps pixels and removes itself', () => {
  const session = new Map();
  const app = launch({}, session);
  assert.equal(app.overlay.height, 1536);
  assert.equal(app.overlay['aria-hidden'], 'true');
  assert.match(app.overlay.style.cssText, /pointer-events:none/);
  assert.equal(app.outline, [...read('brand/wordmark.svg').matchAll(/ d="([^"]+)"/g)].map(m => m[1]).join(''));
  for (const t of [340, 805, 950, 1310, 1850]) { app.advance(t); assert.ok(app.overlay); }
  assert.ok(+app.overlay.style.opacity < .5);
  app.advance(1960);
  app.clean();
  launch({}, session).clean();
  const tv = launch({tv: true}, session);
  assert.ok(tv.overlay);
  tv.expire();
  tv.clean();
  launch({tv: true}, session).clean();
});
test('the iPhone starts after its cover goes away, unless already dismissed', () => {
  for (const tap of [false, true]) {
    const app = launch({ios: true});
    assert.ok(!app.overlay);
    if (tap) app.fire('touchstart');
    app.fire('load');
    assert.equal(!!app.overlay, !tap);
    app.fire('pagehide');
    app.clean();
  }
});
for (const opt of [{warm:true}, {hidden:true}, {reduce:true}, {noCanvas:true}, {noStorage:true},
  {hash:'#/watch/23'}, {hash:'#/home?title=x'}, {query:'?play=3'}, {late:1900}]) {
  test('skip on ' + JSON.stringify(opt), () => launch(opt).clean());
}
for (const event of ['pointerdown','touchstart','keydown','wheel','pagehide','visibilitychange','hashchange']) {
  test('first ' + event + ' dismisses cleanly', () => {
    const app = launch({tv:true});
    assert.ok(app.overlay);
    app.fire(event);
    app.advance(80);
    app.clean();
  });
}
test('mobile layout can announce its initial size before the first frame', () => {
  const app = launch();
  const initial = app.overlay;
  assert.ok(initial);
  app.resize(390, 844);
  app.advance(43);
  app.resize(390, 844);
  app.advance(1300);
  assert.equal(app.overlay, initial);
  app.advance(1960);
  app.clean();
});
test('an actual viewport change dismisses on the next frame', () => {
  for (const [w, h] of [[844,390], [390,650], [500,844]]) {
    const app = launch();
    assert.ok(app.overlay);
    app.resize(w,h);
    app.advance(10);
    app.clean();
  }
});
test('motion preference changes during startup', () => {
  const app = launch();
  app.still.matches = true;
  app.advance(200);
  app.clean();
});
test('the Android TV shell draws its own intro: the TV page skips, other pages and older shells do not', () => {
  const session = new Map();
  launch({tv: true, shell: {drawsIntro: () => true}}, session).clean();
  assert.equal(session.size, 0, 'a reload after the native intro still asks the shell');
  for (const shell of [{}, {drawsIntro: () => false}, {drawsIntro() { throw Error('gone'); }}, {drawsIntro: () => 'true'}]) {
    const app = launch({tv: true, shell});
    assert.ok(app.overlay, JSON.stringify(shell));
    app.fire('keydown');
    app.clean();
  }
  let asked = false;
  const site = launch({shell: {drawsIntro() { asked = true; return true; }}});
  assert.ok(site.overlay, 'only the TV route asks the shell');
  assert.ok(!asked);
  site.fire('pagehide');
  site.clean();
});
