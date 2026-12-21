// Day 10, show-resume team (docs/EPISODES.md "Day 10: resuming a show"), U10-4: after S2 E1 was watched to 0:43 (the
// sandbox's 3-minute episodes; S1 E3, S2 E2 and S2 E3 watched to the end before), the title sheet offered
// "Get & play S1 E4". A 43 s point was a "peek" (under RESUME_AFTER, 120 s) whatever the runtime, so the episode
// played last before it, S1 E3, decided. The TV's rule is apps/tv-web/tests/resume10.test.js.
// Run: node --test tests/d10_resume.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};
const ctx = vm.createContext({});
vm.runInContext(slice('function isResumable(', 'function playButton('), ctx);
vm.runInContext(slice('function primaryTarget(', 'function tag('), ctx);

// Mr Halfway as the catalog lists it: 3 seasons of 6, all aired.
const show = { kind: 'series', episodes: [] };
for (let s = 1; s <= 3; s++) for (let e = 1; e <= 6; e++) show.episodes.push({ season: s, episode: e, released: '2018-09-25' });
const at = (s, e, position, duration, played_at, hidden = false) => ({ season: s, episodes: [e], position, duration, played_at, hidden });
const pick = (local) => JSON.parse(JSON.stringify(ctx.primaryTarget(show, { local })));
// The user team's sandbox (2026-11-22 19:07–19:17 UTC): S1 episodes are 20 s, S2 episodes 3 minutes.
const before = [at(1, 3, 20, 20, 1000), at(2, 2, 180, 180, 900), at(2, 3, 180, 180, 950)];

test('U10-4: the episode played last, part-watched to 0:43 of 3:00, is resumed', () => {
  // Was { season: 1, episode: 4 } ("Get & play S1 E4"): 0:43 was a peek, so S1 E3 (finished) decided.
  assert.deepEqual(pick([...before, at(2, 1, 43, 180, 1100)]), { season: 2, episode: 1 });
});
test('U10-4: the episode played last watched to the end: the one after it', () => {
  assert.deepEqual(pick([at(1, 3, 20, 20, 900), at(2, 3, 180, 180, 1000)]), { season: 2, episode: 4 });
});
test('a short episode counts from a tenth of its runtime; 20 minutes and up keep two minutes', () => {
  assert.equal(ctx.isResumable({ position: 43, duration: 180 }), true);
  assert.equal(ctx.isResumable({ position: 10, duration: 180 }), false, 'a 10 s peek at a 3-minute episode');
  assert.equal(ctx.isResumable({ position: 172, duration: 180 }), false, 'past 95 %: watched');
  assert.equal(ctx.isResumable({ position: 43, duration: 1500 }), false, 'a 43 s peek at a 25-minute episode');
  assert.equal(ctx.isResumable({ position: 119, duration: 1200 }), false);
  assert.equal(ctx.isResumable({ position: 120, duration: 1200 }), true);
  // A peek still doesn't count as where the viewer is: S1 E3, finished before it, decides.
  assert.deepEqual(pick([...before, at(2, 1, 10, 180, 1100)]), { season: 1, episode: 4 });
});
// Day 10 review (web, 3): the button is rendered, not its source matched. renderPrimary's own lines (from the label to
// the title) run with the real playButton, isResumable, fmtClock and epShort, and the test reads what it shows.
const button = vm.createContext({
  state: { admin: false },
  h: (tag, attrs, ...kids) => ({ tag, attrs, kids, dataset: {}, addEventListener() {} }),
  icon: () => ({ tag: 'svg' }),
});
vm.runInContext(slice('function fmtClock(', 'function sheetFor('), button);
vm.runInContext(slice('const epShort = ', '\n'), button);
vm.runInContext(slice('function isResumable(', 'function episodeSeen('), button);
vm.runInContext(slice('function playButton(', '// A slow action says so'), button);
const labelLine = slice('const label = target ? epShort(target.season, target.episode) : "";', '\n');
// (Day 16: the slice ends before web 2's damaged-copy lines; replaceChildren(btn) is no longer the first line after.)
// (Round 11 area 11: the new button is `nb`, whose attributes and words the sheet's one button then takes.)
vm.runInContext(slice('const RESUME_FROM = ', '\n'), button);
const buttonLines = slice('const nb = playButton(have, {', '      // Day 16, web 2 (U16-7)');
vm.runInContext(`function primaryButton(target, have) {\n${labelLine}\n${buttonLines}\nreturn nb; }`, button);
const shown = (target, have) => {
  const btn = button.primaryButton(target, { media: { title: 'Sandbox.Show.S02E01.mkv' }, ...have });
  assert.equal(btn.dataset.primary, have.position >= 10 && ctx.isResumable(have) ? 'resume' : undefined);
  return { words: btn.kids.find((k) => k.tag === 'span').kids.join(''), name: btn.attrs['aria-label'], title: btn.title };
};
test('the main button says where it resumes ("Resume S2 E1 · 0:43")', () => {
  assert.deepEqual(shown({ season: 2, episode: 1 }, { position: 43, duration: 180 }),
    { words: 'Resume S2 E1 · 0:43', name: 'Resume S2 E1 · 0:43', title: 'Continue from 0:43' });
  // A peek isn't a place to resume: it plays the episode, with no time.
  assert.deepEqual(shown({ season: 2, episode: 1 }, { position: 10, duration: 180 }),
    { words: 'Play S2 E1', name: 'Play S2 E1', title: undefined });
  // A film (no episode): "Resume" alone, as before.
  assert.deepEqual(shown(null, { position: 600, duration: 6000 }), { words: 'Resume', name: 'Resume', title: 'Continue from 10:00' });
});
