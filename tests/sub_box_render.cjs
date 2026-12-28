'use strict';
// 12-24 (owner: the black bar; docs/PLAY-NOW.md "12-24: one soft box"): Settings → Subtitle look → Box draws one soft
// rounded box around all of a cue's lines, as wide as the longest, instead of a hard bar behind each line. None and
// Shadow are unchanged in the page. Apple's fullscreen player gets the same one box on the cue's block
// (`video::-webkit-media-text-track-display`) and a clear `video::cue`, as plain rules (a person's own caption settings
// still win), for Shadow too: iOS's own look there is the bar per line the owner disliked. The mini player (PiP) keeps
// iOS's own box: iOS ignores these rules there (measured on the real phone), and a browser test of our CSS can't show
// what iOS paints, so nothing here claims a PiP look.
// Rendered with the real styles.css in a real Chrome, phone and desktop sizes; no console error.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/sub_box_render.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const css = fs.readFileSync('app/static/styles.css', 'utf8');

const ONE = ['Where were you?'];
const TWO = ['Where were you last night?', 'I waited for an hour.'];
const THREE = ['I told you already, I was at the station waiting for the last train home,',
  'and nobody came, not the driver, not the guard, not a single person on the platform,', 'so I walked.'];

// Draws `lines` in a player-sized stage under the account's look `sub` and reports what the browser laid out.
function draw(sub, lines) {
  document.documentElement.dataset.sub = sub;
  document.querySelector('#sbx-stage')?.remove();
  const stage = document.createElement('div');
  stage.id = 'sbx-stage';
  stage.className = 'player-stage';
  stage.style.cssText = 'position:fixed;inset:0;background:#fff;z-index:99999';
  const subs = document.createElement('div');
  subs.className = 'player-subs';
  for (const line of lines) subs.append(Object.assign(document.createElement('span'), { textContent: line }));
  stage.append(subs);
  document.body.append(stage);
  const s = getComputedStyle(subs), box = subs.getBoundingClientRect(), fs = parseFloat(s.fontSize);
  // The drawn words (Range rects of the text): a wrapped span is as wide as the layer, so its rect says nothing.
  const words = [];
  for (const n of subs.children) { const range = document.createRange(); range.selectNodeContents(n); words.push(...[...range.getClientRects()].filter((q) => q.width > 1)); }
  const spans = [...subs.children].map((n) => {
    const r = n.getBoundingClientRect(), c = getComputedStyle(n);
    return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, bg: c.backgroundColor, radius: c.borderTopLeftRadius };
  });
  return { bg: s.backgroundColor, radius: parseFloat(s.borderTopLeftRadius) / fs, pad: ['Top', 'Right', 'Bottom', 'Left'].map((k) => parseFloat(s[`padding${k}`]) / fs),
    shadow: s.textShadow, fs, box: { top: box.top, bottom: box.bottom, left: box.left, right: box.right, width: box.width },
    stage: innerWidth, spans, lines: words.length, wordsWide: words.length ? Math.max(...words.map((q) => q.right)) - Math.min(...words.map((q) => q.left)) : 0,
    padX: parseFloat(s.paddingLeft) + parseFloat(s.paddingRight) };
}

const alpha = (rgba) => { const m = /rgba?\(([^)]+)\)/.exec(rgba); const p = m ? m[1].split(',').map(Number) : []; return p.length === 4 ? p[3] : p.length === 3 ? 1 : 0; };

for (const [name, opts] of [['phone portrait', { viewport: { width: 390, height: 844 }, mobile: true }],
  ['phone landscape', { viewport: { width: 844, height: 390 }, mobile: true }], ['desktop', {}]]) {
  test(`Box, ${name}: one soft rounded box around 1, 2 and 3 lines, no bar per line, no box between cues`, { skip }, async () => {
    const b = await launch(opts);
    try {
      await b.open('#/home');
      for (const lines of [ONE, TWO, THREE]) {
        const got = await b.evaluate(draw, 'm-box', lines);
        const what = `${lines.length} line(s)`;
        assert.ok(alpha(got.bg) >= 0.75, `${what}: the box is at least as dark as the old bars (0.75): ${got.bg}`);
        assert.ok(got.radius >= 0.4, `${what}: rounded (${got.radius.toFixed(2)}em)`);
        // Lighter than the trial's 0.3em 0.7em 0.36em on every side, and not flush with the words.
        const trial = [0.3, 0.7, 0.36, 0.7];
        got.pad.forEach((p, i) => assert.ok(p > 0.05 && p < trial[i], `${what}: padding side ${i} ${p.toFixed(2)}em, under ${trial[i]}em`));
        for (const s of got.spans) {
          assert.equal(alpha(s.bg), 0, `${what}: no bar behind a line (before: ${s.bg})`);
          assert.ok(s.left >= got.box.left - 0.5 && s.right <= got.box.right + 0.5 && s.top >= got.box.top - 0.5 && s.bottom <= got.box.bottom + 0.5,
            `${what}: every line inside the one box`);
        }
        // One shape: the lines touch (no gap between bars), and the box is only as wide as the longest line.
        for (let i = 1; i < got.spans.length; i++) assert.ok(got.spans[i].top - got.spans[i - 1].bottom < 0.5, `${what}: no gap between lines`);
        // A cue that fits on its lines hugs its words with CSS alone. One that wraps hugs only once the player measures
        // it (tests/sub_box_player.cjs); here, with no player, it stands at its cap.
        if (got.lines === lines.length) {
          assert.ok(got.box.width <= got.wordsWide + got.padX + 2, `${what}: the box hugs the words (${got.box.width} for ${got.wordsWide} + ${got.padX} padding)`);
        }
        assert.ok(got.box.width <= Math.min(0.88 * got.stage, 30 * got.fs) + 1, `${what}: at most 88% wide or 30em`);
      }
      const empty = await b.evaluate(draw, 'm-box', []);
      assert.equal(alpha(empty.bg), 0, 'between cues: no empty box on the picture');
      assert.deepEqual(await b.errors(), [], 'no console error');
    } finally {
      await b.close();
    }
  });
}

test('None and Shadow in the page are as they were: no box at all, their own edge', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    for (const sub of ['m-none', 'l-none', 'm-shadow', '']) {
      const got = await b.evaluate(draw, sub, TWO);
      assert.equal(alpha(got.bg), 0, `${sub || 'no look'}: no box`);
      assert.ok(got.spans.every((s) => alpha(s.bg) === 0), `${sub || 'no look'}: no bar per line`);
      assert.deepEqual(got.pad, [0, 0, 0, 0], `${sub || 'no look'}: no padding`);
      assert.notEqual(got.shadow, 'none', `${sub || 'no look'}: keeps its edge`);
    }
    assert.deepEqual(await b.errors(), [], 'no console error');
  } finally {
    await b.close();
  }
});

test('Apple\'s fullscreen player: one box on the cue\'s block with the box\'s colour, corners and padding, no box per line, for every look but None, never !important', () => {
  const block = /html:not\(\[data-sub\$=none\]\) video::-webkit-media-text-track-display \{([^}]*)\}/.exec(css);
  assert.ok(block, 'a box on the cue\'s block (before: none, so iOS drew its hard black bar per line)');
  const cue = /html:not\(\[data-sub\$=none\]\) video::cue \{([^}]*)\}/.exec(css);
  assert.ok(cue, 'a video::cue rule');
  assert.match(cue[1], /background:transparent;/, 'no box per line (on the iPhone a ::cue box painted a box in a box)');
  assert.doesNotMatch(cue[1], /padding|border-radius/, 'the per-line cue has no box shape of its own');
  const box = /\[data-sub\$=box\] \.player-subs \{([^}]*)\}/.exec(css)[1];
  for (const prop of ['padding', 'border-radius', 'background']) {
    const want = new RegExp(`(?:^|\\n|;)\\s*${prop}:([^;]+);`).exec(box)?.[1];
    assert.ok(want, `the box has ${prop}`);
    assert.match(block[1], new RegExp(`${prop}:${want.replace(/[()/.]/g, '\\$&')};`), `the cue block's ${prop} is the box's (${want})`);
  }
  assert.doesNotMatch(block[1] + cue[1], /!important/, 'a person\'s own caption settings win');
});
