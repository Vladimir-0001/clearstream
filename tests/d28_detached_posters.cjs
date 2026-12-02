'use strict';
// Regression: a detached search poster still owns its shared request after document.images loses it.
// D28_APP allows the same test to run against the baseline source.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.env.D28_APP || 'app/static/app.js', 'utf8');
const part = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)));

function setup({ weak = true } = {}) {
  const refs = [];
  class Ref {
    constructor(target) { this.target = target; refs.push(this); }
    deref() { return this.target; }
  }
  class Element {
    constructor() { this.nodeType = 1; this.attrs = {}; this.complete = false; this.isConnected = true; }
    setAttribute(k, v) { this.attrs[k] = v; }
    getAttribute(k) { return this.attrs[k] ?? null; }
    removeAttribute(k) { delete this.attrs[k]; }
    set src(v) { this.setAttribute('src', v); }
    set srcset(v) { this.setAttribute('srcset', v); }
    closest() { return this.inPlayer ? {} : null; }
    append() {}
    addEventListener() {}
  }
  const images = [];
  const ctx = vm.createContext({
    Set, WeakRef: weak ? Ref : undefined, Node: Element,
    document: { images, createElement: () => new Element() },
  });
  // Evaluate the actual registry, h and holdArt, rather than a duplicate implementation.
  vm.runInContext(`${source.match(/^const artImages = .*;$/m)?.[0] || ''}
    ${part('function h(', '// Icons come from')}
    ${part('let heldArt =', '// frontend-perf (round 4)')}
    this.h = h; this.hold = holdArt;
    this.registry = typeof artImages === 'undefined' ? null : artImages;`, ctx);
  return { ctx, refs, images, Element };
}

test('search rerenders: detached and visible owners of the same poster are cancelled together', () => {
  const { ctx, images } = setup();
  const url = 'https://images.metahub.space/poster/small/tt0133093/img';
  const detached = ctx.h('img', { src: url });
  detached.isConnected = false;
  const visible = ctx.h('img', { src: url, srcset: '/poster?w=342 342w' });
  images.push(visible);
  ctx.hold(true);
  assert.equal(detached.getAttribute('src'), null, 'the detached owner must release the shared request');
  assert.equal(visible.getAttribute('src'), null);
  assert.equal(visible.getAttribute('srcset'), null);
  ctx.hold(false);
  assert.equal(detached.getAttribute('src'), null, 'never restart an off-page image');
  assert.equal(visible.getAttribute('src'), url);
  assert.equal(visible.getAttribute('srcset'), '/poster?w=342 342w');
  ctx.hold(false);
  assert.equal(visible.getAttribute('src'), url, 'a second close is harmless');
});

test('finished images and player art stay; images outside h are covered too', () => {
  const { ctx, images, Element } = setup();
  const finished = ctx.h('img', { src: '/finished' }); finished.complete = true;
  const player = ctx.h('img', { src: '/player' }); player.inPlayer = true;
  const external = new Element(); external.src = '/external'; images.push(external);
  ctx.hold(true);
  assert.equal(finished.getAttribute('src'), '/finished');
  assert.equal(player.getAttribute('src'), '/player');
  assert.equal(external.getAttribute('src'), null);
  external.isConnected = false;
  ctx.hold(false);
  assert.equal(external.getAttribute('src'), null, 'a rerender during playback is not restored');
});

test('registry keeps weak references only and prunes collected images at playback', () => {
  const { ctx, refs } = setup();
  ctx.h('img', { src: '/collected' });
  const live = ctx.h('img', { src: '/live' });
  ctx.h(live, { alt: 'reused node' });
  assert.ok(ctx.registry, 'image registry exists');
  assert.equal(ctx.registry.size, 2, 'reusing an existing node never adds a second wrapper');
  assert.ok([...ctx.registry].every((r) => refs.includes(r)));
  refs[0].target = undefined;
  ctx.hold(true);
  assert.equal(ctx.registry.size, 1);
  assert.equal(live.getAttribute('src'), null);
});

test('an older engine without WeakRef keeps the document-images hold and restore behavior', () => {
  const { ctx, images } = setup({ weak: false });
  const img = ctx.h('img', { src: '/visible' });
  images.push(img);
  ctx.hold(true);
  assert.equal(img.getAttribute('src'), null);
  ctx.hold(false);
  assert.equal(img.getAttribute('src'), '/visible');
});
