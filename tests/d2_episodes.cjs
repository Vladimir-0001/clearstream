// Day 2, episodes-catalog team (docs/EPISODES.md "Day 2"): user-team findings F2 and F4.
// F2: "Sandbox Show" (S01E01-E03, no catalog match) played S01E03 from its card; Play now follows the title sheet's rule.
// F4: Mr Halfway's sheet said "26 episodes in your library" and "27 episodes ready" (the 27th a special).
// Run: node --test tests/*.cjs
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
vm.runInContext(slice('const RESUME_FROM = ', '\n'), ctx); // #309: started counts from the player's own RESUME_FROM
vm.runInContext(slice('function isResumable(', 'function playButton('), ctx);
vm.runInContext(slice('function primaryTarget(', 'function tag('), ctx);
vm.runInContext(slice('function plural(', '// A season pack'), ctx); // day 29 lean: episodeCount's helper
vm.runInContext(slice('function libraryPlayFile(', 'function completionMeter('), ctx);

// A library group's file as /api/library sends it (app/routers/library.py collection()).
const file = (id, season, episode, extra = {}) => ({
  media: { id, rel_path: `Sandbox Show/Season 01/Sandbox Show S01E0${episode}.mkv` }, season, episodes: season == null ? [] : [episode],
  position: 0, duration: 0, hidden: false, played_at: 0, ...extra,
});
const show = (files) => ({ kind: 'series', name: 'Sandbox Show', title: null, files, resume: null });
const playing = (group) => ctx.libraryPlayFile(group)?.media.id ?? null;
const NOW = 1_800_000_000;

test('nothing played: Play starts the first episode, whatever order the files come in', () => {
  // The user team's sandbox: E03 (media 78532) first in the list, and Play started it.
  assert.equal(playing(show([file(78532, 1, 3), file(78530, 1, 1), file(78531, 1, 2)])), 78530);
});

test('an episode watched to the end: Play offers the next one; half watched: it resumes that one', () => {
  const done = { position: 19.5, duration: 20, played_at: NOW };
  assert.equal(playing(show([file(3, 1, 3), file(1, 1, 1, done), file(2, 1, 2)])), 2);
  const half = { position: 600, duration: 1500, played_at: NOW + 10 };
  assert.equal(playing(show([file(3, 1, 3), file(1, 1, 1, done), file(2, 1, 2, half)])), 2);
  // The last one finished: the show starts over, as the title sheet does.
  const last = { position: 19.9, duration: 20, played_at: NOW + 20 };
  assert.equal(playing(show([file(3, 1, 3, last), file(1, 1, 1, done), file(2, 1, 2, done)])), 1);
});

test('files whose names give no episode leave Play to the old rule', () => {
  assert.equal(ctx.libraryPlayFile(show([file(7, null, 0), file(8, null, 0)])), null);
});

test('the show card and the files sheet both play libraryPlayFile', () => {
  // Bug #61: the card reads libraryTarget, whose `file` is libraryPlayFile's (tests/b61_library_next.cjs renders it).
  assert.match(slice('function collectionShow(', 'function collectionMovie('), /const pick = libraryTarget\(group\);\s+const have = pick\.file \|\|/);
  assert.match(slice('function collectionOpen(', 'function libraryPlayFile('), /primary: single \|\| m === main/);
});

test('episodes and specials are counted apart: "26 episodes + 1 special"', () => {
  assert.equal(ctx.episodeCount(26, 1), '26 episodes + 1 special');
  assert.equal(ctx.episodeCount(1), '1 episode');
  assert.equal(ctx.episodeCount(0, 2), '2 specials');
  assert.equal(ctx.episodeCount(0, 0), '0 episodes');
});

test('the sheet header and Availability read one count', () => {
  // Mr Halfway: 26 regular episodes and "The Visitor" (S00E02) on disk.
  const local = [{ season: 0, episodes: [2] }];
  for (let s = 1; s <= 3; s++) for (let e = 1; e <= (s === 3 ? 8 : 9); e++) local.push({ season: s, episodes: [e] });
  const full = { local, summary: { ready: 26, specials_ready: 1, missing: 0 } };
  assert.deepEqual({ ...ctx.libraryEpisodes(full) }, { episodes: 26, specials: 1 });
  // While downloads are still being checked, the files alone say the same.
  assert.deepEqual({ ...ctx.libraryEpisodes({ local, partial: true, summary: null }) }, { episodes: 26, specials: 1 });
  // Day 28 round 2 (docs/UI.md): the count is said in one place now, the sheet header while downloads are checked;
  // Availability no longer repeats it ("125 episodes ready").
  assert.equal(source.match(/const { episodes, specials } = libraryEpisodes\(sheet\.avail\)/g)?.length, 1);
  assert.doesNotMatch(source, /`\$\{episodeCount\(episodes, specials\)\} ready`/);
  assert.match(source, /`\$\{episodeCount\(episodes, specials\)\} in your library`/);
});
